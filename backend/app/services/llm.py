"""LLM 服务：OpenAI 兼容协议（默认 DeepSeek），未配置 API Key 时返回 None 由上层降级。

提供两条调用通道：
1) LLMService：直接 httpx 调 /chat/completions（检索问答、自动打标签等仍用，含 JSON mode）
2) get_chat_model()：返回 LangChain ChatOpenAI 实例，支持 bind_tools() 原生 function calling

两条通道都支持「按用户覆盖」：用户在设置里填了自己的 Key / 接口地址 / 模型时，
对话、检索问答、打标签、生成知识树都用用户自己的配置；没填就用系统配置。
所有调用都有超时上限和重试次数上限，最坏情况下也会在几十秒内返回，不让用户干等。
"""
import asyncio
import json
import logging

import httpx

from ..config import settings

logger = logging.getLogger("zhinan.llm")


def get_chat_model(temperature: float = 0.3, model: str | None = None,
                   api_key: str | None = None, api_base: str | None = None):
    """返回 LangChain ChatOpenAI 实例（指向 DeepSeek，兼容 OpenAI function calling 协议）。

    用于 agent/graph.py 的 llm_decision 节点：bind_tools 后让 LLM 自动决定调用哪个工具。
    支持 per-user 覆盖：若传入 api_key/api_base 则使用用户自定义配置，否则用系统默认。
    未配置 API Key 时抛 RuntimeError，由调用方降级到规则分支。
    """
    use_key, use_base, use_model = _resolve(model, api_key, api_base)
    if not use_key:
        raise RuntimeError("LLM 未启用（LLM_API_KEY 为空），无法使用 LangChain Tool Calling")
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(
        model=use_model,
        api_key=use_key,
        base_url=use_base,
        temperature=temperature,
        max_tokens=settings.llm_max_tokens,
        timeout=settings.llm_timeout_seconds,      # 单次调用的上限：超时按失败处理，由上层降级
        max_retries=1,
    )


def _resolve(model: str | None, api_key: str | None, api_base: str | None) -> tuple[str, str, str]:
    """决定这次调用用哪个 Key、发往哪个地址、用哪个模型。

    用用户自己的 Key 时，接口地址听用户的；用系统 Key 时地址固定是系统配置的那一个。
    两者绝不混用：否则别人只要在设置里填一个地址、不填 Key，服务器的 Key 就会被发到那个地址去。
    """
    if api_key:
        return api_key, (api_base or settings.llm_api_base), (model or settings.llm_model)
    return settings.llm_api_key, settings.llm_api_base, (model or settings.llm_model)


def _active_provider(conf: dict) -> dict | None:
    """取出用户当前激活的服务商配置档（不存在或没有 Key 时返回 None）。"""
    pid = str(conf.get("active_provider_id") or "").strip()
    if not pid:
        return None
    providers = conf.get("llm_providers")
    if not isinstance(providers, list):
        return None
    for p in providers:
        if isinstance(p, dict) and str(p.get("id") or "") == pid:
            return p
    return None


def user_llm_options(user) -> dict:
    """用户自己配置的 LLM 参数（优先当前激活的多服务商配置档，其次兼容旧版单套配置）。

    接口地址只在用户自己也填了 Key 时才带上（见 _resolve），防止系统 Key 发往自定义地址。
    """
    if user is None:
        return {}
    try:
        conf = user.settings_dict()
    except Exception:  # noqa: BLE001
        return {}
    active_model = str(conf.get("active_model") or "").strip()
    prov = _active_provider(conf)
    if prov is not None:
        pkey = str(prov.get("api_key") or "").strip()
        pbase = str(prov.get("api_base") or "").strip()
        models = [str(m).strip() for m in (prov.get("models") or []) if str(m).strip()]
        pmodel = active_model or (models[0] if models else "")
        if pkey:
            opts = {"api_key": pkey, "api_base": pbase, "model": pmodel}
            return {k: v for k, v in opts.items() if v}
    # 兼容系统默认通道（可只切系统内模型）与旧版单套自定义配置
    opts = {"model": active_model or conf.get("llm_model")}
    if conf.get("llm_api_key"):
        opts["api_key"], opts["api_base"] = conf["llm_api_key"], conf.get("llm_api_base")
    return {k: v for k, v in opts.items() if v}


def user_vision_options(user) -> dict:
    """用户当前激活服务商配置的视觉模型（仅在同时配置了用户自己的 Key、地址与视觉模型名时生效）。"""
    if user is None:
        return {}
    try:
        conf = user.settings_dict()
    except Exception:  # noqa: BLE001
        return {}
    prov = _active_provider(conf)
    if prov is None:
        return {}
    key = str(prov.get("api_key") or "").strip()
    base = str(prov.get("api_base") or "").strip()
    vmodel = str(prov.get("vision_model") or "").strip()
    if key and base and vmodel:
        return {"api_key": key, "api_base": base, "model": vmodel}
    return {}


def llm_available(user=None) -> bool:
    """有没有可用的模型：系统配置了 Key，或者这个用户自己配了 Key。"""
    return settings.llm_enabled or bool(user_llm_options(user).get("api_key"))


SYSTEM_PROMPT = (
    "你是「知南·Echo」，一名懂学习、知节奏的大学生学业助手智能体。"
    "你说话亲切、简洁、有条理，善用简短的分点表达，不啰嗦。"
    "当用户的请求与学习管理（资料、DDL、复习）无关时，礼貌地把话题引回学习。"
)

JSON_INSTRUCTION = "请只输出一个合法的 JSON 对象，不要输出任何其他文字、注释或代码块标记。"


class LLMService:
    @property
    def enabled(self) -> bool:
        return settings.llm_enabled

    async def chat(
        self,
        messages: list[dict],
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
        api_key: str | None = None,
        api_base: str | None = None,
    ) -> str | None:
        """调用 chat/completions；失败或未配置时返回 None。

        只对「限流(429)、服务端错误(5xx)、超时、连接失败」重试，退避 1 秒、3 秒各一次；
        参数错误、Key 无效这类重试也没用的错误直接返回 None。
        主模型彻底失败时自动降级到轻量模型。传入 api_key/api_base 则用用户自己的配置。
        """
        use_key, use_base, _ = _resolve(model, api_key, api_base)
        if not use_key:
            return None
        base_payload = {
            "messages": messages,
            "temperature": settings.llm_temperature if temperature is None else temperature,
            "max_tokens": settings.llm_max_tokens if max_tokens is None else max_tokens,
        }
        if json_mode:
            base_payload["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {use_key}"}

        async def _call(model_name: str) -> str | None:
            payload = {**base_payload, "model": model_name}
            budget = int(payload.get("max_tokens") or 0)
            boosted = False
            attempts = 0
            while attempts < 5:
                if attempts:
                    await asyncio.sleep((1, 3)[min(attempts - 1, 1)])
                attempts += 1
                try:
                    async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
                        resp = await client.post(
                            f"{use_base.rstrip('/')}/chat/completions",
                            json=payload, headers=headers,
                        )
                        if resp.status_code == 429 or resp.status_code >= 500:
                            logger.warning("LLM 暂时不可用(%s %s)，稍后重试", model_name, resp.status_code)
                            continue
                        if resp.status_code >= 400:
                            # 401 Key 无效、402 余额不足、400 参数错误：重试没有意义
                            logger.warning("LLM 调用被拒绝(%s %s)，不再重试", model_name, resp.status_code)
                            return None
                        data = resp.json()
                        choice = (data.get("choices") or [{}])[0]
                        message = choice.get("message") or {}
                        content = message.get("content")
                        if isinstance(content, list):          # 少数接口返回内容块
                            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
                        if not (content or "").strip() and choice.get("finish_reason") == "length" \
                                and budget and not boosted:
                            # 推理型模型把额度花在了思考上：放宽一次输出上限再要一遍
                            payload["max_tokens"] = min(budget * 3, 8192)
                            boosted = True
                            attempts -= 1
                            continue
                        return content or ""
                except Exception as exc:  # noqa: BLE001
                    logger.warning("LLM 调用失败(%s): %s", model_name, str(exc)[:80])
            return None

        primary = model or settings.llm_model
        result = await _call(primary)
        if result is not None:
            return result
        # 主模型不可用 → 降级轻量模型（如 glm-4.7 限流时退到 glm-4-flash）
        fast = settings.llm_fast_model
        if not model and api_key is None and primary != fast:
            logger.warning("主模型 %s 不可用，降级到 %s", primary, fast)
            return await _call(fast)
        return None

    async def chat_json(self, user_prompt: str, system: str | None = None,
                        model: str | None = None, **overrides) -> dict | None:
        """要求模型输出 JSON 并解析；失败返回 None。overrides 可带 api_key / api_base（用户自己的配置）。"""
        content = await self.chat(
            [{"role": "system", "content": (system or SYSTEM_PROMPT) + "\n" + JSON_INSTRUCTION},
             {"role": "user", "content": user_prompt}],
            json_mode=True, temperature=0.1, model=model, **overrides,
        )
        if content is None:
            return None
        return self._loads(content)

    @staticmethod
    def _loads(content: str) -> dict | None:
        if isinstance(content, dict):
            return content
        content = (content or "").strip()
        if content.startswith("```"):
            content = content.strip("`")
            if content.startswith("json"):
                content = content[4:]
            content = content.strip()
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            start, end = content.find("{"), content.rfind("}")
            if 0 <= start < end:
                try:
                    return json.loads(content[start:end + 1])
                except json.JSONDecodeError:
                    return None
        return None


llm = LLMService()
