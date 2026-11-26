"""用户资料与设置路由：头像/昵称/邮箱、改密码、外观与通知偏好、模型配置（用户自己的 Key）、
清除对话历史、注销账号。"""
import asyncio
import contextlib
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import time
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.orm import Session

from ..config import settings
from ..database import get_db
from ..models import (ChatMessage, ChatSession, Chunk, Course, DDL, DocumentFile, Exam, Notification,
                      ReviewTask, User)
from ..schemas import (DeleteAccountIn, FetchModelsIn, PasswordIn, ProfileIn, ProviderActivateIn,
                       ProviderUpsertIn, TestLlmIn, TestWebhookIn, is_valid_email)
from ..security import get_current_user, hash_password, verify_password
from ..services.ratelimit import enforce, get_limiter
from ..services.seed import DEMO_USERNAMES, reset_demo_account
from ..services.vector_store import vector_store
from ..services.webhook import mask_webhook_url, send_webhook, validate_webhook_url

logger = logging.getLogger("zhinan.user")
router = APIRouter(prefix="/api/user", tags=["user"])

# 用户偏好的默认值。只有这里列出的键可以被修改，其余一律忽略（防止往设置里塞任意内容）
DEFAULT_SETTINGS = {
    "theme": "echo",            # echo(二月兰) / light(白色) / dark(黑色) / summer(夏季暖阳) / winter(冬季雪花)
    "font_size": "medium",      # small / medium / large / xlarge
    "notify_ddl": True,         # DDL 主动提醒开关
    "notify_review": True,      # 每日复习提醒开关
    "notify_sound": True,       # 通知声音
    "webhook_url": "",          # 手机 / 群机器人即时推送地址（飞书/钉钉/企微/Server酱/通用）
    "llm_api_base": "",         # 用户自定义 LLM API Base（留空 = 系统默认地址）
    "llm_api_key": "",          # 用户自己的 API Key（留空 = 系统的，且只会发往系统默认地址）
    "llm_model": "",            # 用户自定义模型名（留空 = 系统默认模型）
}
_KEY_LABELS = {
    "theme": "主题", "font_size": "字号",
    "notify_ddl": "DDL 提醒", "notify_review": "每日复习提醒", "notify_sound": "通知声音",
}
_PREF_VALUE_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
_KEY_PLACEHOLDER = "******"     # 前端回显的占位符，不代表真实 Key
# 接口地址只允许这样的形状：https://主机[:端口][/路径]。用字符白名单从根上排除反斜杠、空格、@ 等
# 会让不同 URL 解析器产生分歧的写法（所以也不支持 IPv6 字面量）
_LLM_BASE_RE = re.compile(r"^https://[A-Za-z0-9.-]+(?::\d{1,5})?(?:/[A-Za-z0-9._~%!$&'()*+,;=:@/-]*)?$")
_BLOCKED_HOSTS = {"localhost", "metadata.google.internal", "100.100.100.200"}   # 后者是阿里云的元数据地址
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal")
_SHARED_ADDRESS_SPACE = ipaddress.ip_network("100.64.0.0/10")       # 运营商级 NAT 段，不属于公网
_CUSTOM_BASE_NEEDS_KEY = "使用自定义接口地址时必须同时填写你自己的 API Key"
_AVATAR_RE = re.compile(r"^(?:data:image/(?:png|jpe?g|gif|webp|bmp);base64,)?[A-Za-z0-9+/=]+$")
_MAX_PROVIDERS = 12
_MAX_MODELS_PER_PROVIDER = 40

# 常用 OpenAI 兼容服务商预设（类似 ZCode / DeepSeek harness：点一下就填好地址与常用模型）
PROVIDER_PRESETS = [
    {
        "key": "deepseek",
        "name": "DeepSeek 官方",
        "api_base": "https://api.deepseek.com/v1",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "vision_model": "",
        "hint": "原生 function calling 强、性价比高",
    },
    {
        "key": "zhipu",
        "name": "智谱 GLM",
        "api_base": "https://open.bigmodel.cn/api/paas/v4",
        "models": ["glm-4-flash", "glm-4.5-air", "glm-4.7"],
        "vision_model": "glm-4v-flash",
        "hint": "含免费 glm-4-flash 与视觉模型 glm-4v-flash",
    },
    {
        "key": "dashscope",
        "name": "阿里百炼（通义千问）",
        "api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": ["qwen-plus", "qwen-turbo", "qwen-max"],
        "vision_model": "qwen-vl-max",
        "hint": "通义千问系列与 Qwen-VL 识图",
    },
    {
        "key": "siliconflow",
        "name": "硅基流动 SiliconFlow",
        "api_base": "https://api.siliconflow.cn/v1",
        "models": ["deepseek-ai/DeepSeek-V3", "Qwen/Qwen2.5-72B-Instruct"],
        "vision_model": "Qwen/Qwen2.5-VL-72B-Instruct",
        "hint": "聚合多款开源大模型与视觉模型",
    },
    {
        "key": "moonshot",
        "name": "月之暗面 Kimi",
        "api_base": "https://api.moonshot.cn/v1",
        "models": ["moonshot-v1-8k", "moonshot-v1-32k", "kimi-k2-0711-preview"],
        "vision_model": "moonshot-v1-8k-vision-preview",
        "hint": "长上下文与 Kimi 视觉接口",
    },
    {
        "key": "openrouter",
        "name": "OpenRouter",
        "api_base": "https://openrouter.ai/api/v1",
        "models": ["deepseek/deepseek-chat", "openai/gpt-4o-mini", "google/gemini-2.5-flash"],
        "vision_model": "openai/gpt-4o-mini",
        "hint": "一站式路由多家海外与开源模型",
    },
    {
        "key": "openai",
        "name": "OpenAI",
        "api_base": "https://api.openai.com/v1",
        "models": ["gpt-4o-mini", "gpt-4o", "o4-mini"],
        "vision_model": "gpt-4o-mini",
        "hint": "OpenAI 官方接口",
    },
]


def _raw_providers(stored: dict) -> list[dict]:
    """从 user.settings 里安全取出已保存的服务商列表（过滤异常脏数据）。"""
    raw = stored.get("llm_providers")
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for p in raw[:_MAX_PROVIDERS]:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "").strip()
        name = str(p.get("name") or "").strip()
        base = str(p.get("api_base") or "").strip()
        if not (pid and name and base):
            continue
        models = [str(m).strip()[:64] for m in (p.get("models") or []) if isinstance(m, str) and m.strip()]
        models = list(dict.fromkeys(models))[:_MAX_MODELS_PER_PROVIDER]
        out.append({
            "id": pid,
            "name": name[:40],
            "api_base": base,
            "api_key": str(p.get("api_key") or "").strip(),
            "models": models,
            "vision_model": str(p.get("vision_model") or "").strip()[:64],
        })
    return out


def _provider_view(p: dict) -> dict:
    """给前端展示的服务商视图：永远不回显明文 api_key。"""
    key = str(p.get("api_key") or "")
    host = ""
    try:
        host = (urlsplit(p.get("api_base") or "").hostname or "").lower()
    except ValueError:
        pass
    return {
        "id": p["id"],
        "name": p["name"],
        "api_base": p["api_base"],
        "host": host,
        "api_key_set": bool(key),
        "api_key_hint": _key_hint(key),
        "models": list(p.get("models") or []),
        "vision_model": p.get("vision_model") or "",
    }


def _system_llm_info() -> dict:
    models = list(dict.fromkeys(m for m in (settings.llm_model, settings.llm_fast_model) if (m or "").strip()))
    return {
        "enabled": settings.llm_enabled,
        "model": settings.llm_model,
        "fast_model": settings.llm_fast_model,
        "models": models,
        "vision_model": settings.vision_model,
    }


def _providers_state(user: User) -> dict:
    stored = user.settings_dict()
    providers = _raw_providers(stored)
    active_id = str(stored.get("active_provider_id") or "").strip()
    active_model = str(stored.get("active_model") or "").strip()
    active_prov = next((p for p in providers if p["id"] == active_id), None)
    if active_id and active_prov is None:
        active_id = ""
        active_model = ""
    sys_info = _system_llm_info()
    if active_prov is not None:
        eff_model = active_model or (active_prov["models"][0] if active_prov["models"] else "")
        active_label = f"{active_prov['name']} · {eff_model}" if eff_model else active_prov["name"]
        active_vision = active_prov.get("vision_model") or sys_info["vision_model"]
    else:
        eff_model = active_model or str(stored.get("llm_model") or "").strip() or sys_info["model"]
        if stored.get("llm_api_key"):
            active_label = f"自定义接口 · {eff_model}"
        elif sys_info["enabled"]:
            active_label = f"系统默认 · {eff_model}"
        else:
            active_label = "本地规则模式"
        active_vision = sys_info["vision_model"]
    return {
        "providers": [_provider_view(p) for p in providers],
        "active_provider_id": active_id,
        "active_model": eff_model if (active_prov is not None or active_model) else "",
        "effective_model": eff_model,
        "active_label": active_label,
        "active_vision_model": active_vision,
        "system_llm": sys_info,
        "presets": PROVIDER_PRESETS,
    }


def _merge_settings(user: User) -> dict:
    """默认值 + 用户已保存的设置（类型不对的旧数据一律忽略）。"""
    stored = user.settings_dict()
    merged = {k: v for k, v in stored.items()
              if k in DEFAULT_SETTINGS and type(v) is type(DEFAULT_SETTINGS[k])}   # noqa: E721 — 就是要严格同类型
    return {**DEFAULT_SETTINGS, **merged}


def _key_hint(key: str) -> str:
    """只露头尾：sk-****abcd。太短的 Key 连头尾都不露。"""
    if len(key) < 8:
        return "****" if key else ""
    return f"{key[:2]}****{key[-4:]}"


def _settings_view(s: dict) -> dict:
    """给浏览端的设置视图：永远不包含明文 Key 或带密钥的 Webhook 地址。"""
    return {
        "theme": s["theme"], "font_size": s["font_size"],
        "notify_ddl": bool(s["notify_ddl"]),
        "notify_review": bool(s.get("notify_review", True)),
        "notify_sound": bool(s["notify_sound"]),
        "email_enabled": bool(settings.email_enabled),
        "webhook_url_set": bool(s["webhook_url"]),
        "webhook_url_hint": mask_webhook_url(s["webhook_url"]),
        "llm_api_base": s["llm_api_base"], "llm_model": s["llm_model"],
        "llm_api_key_set": bool(s["llm_api_key"]),
        "llm_api_key_hint": _key_hint(s["llm_api_key"]),
    }


# ----------------------------- 接口地址校验（防 SSRF） -----------------------------
def _host_is_internal(host: str) -> bool:
    """本机、内网、链路本地、保留地址、云厂商元数据地址，以及 .local / .internal 这类内部域名。"""
    host = host.rstrip(".")
    if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_HOST_SUFFIXES):
        return True
    labels = host.split(".")
    if all(label.isdigit() for label in labels):                 # 点分十进制的 IP 字面量
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:                                       # 999.1.1.1 这类写法各系统解释不一，直接拒
            return True
        return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified or ip in _SHARED_ADDRESS_SPACE)
    # 没有点的主机名会被容器 / 内网的搜索域补全成内部服务；0x7f.1、127.1 这类写法不是合法域名，
    # 却会被系统解析器当成 IP（指到本机）
    return "." not in host or any(label.isdigit() or label.startswith("0x") for label in labels)


def validate_llm_base(value: str) -> str:
    """校验用户填的模型接口地址，返回规范化后的值（空串 = 用系统默认地址）；不合法直接 400。"""
    base = (value or "").strip().rstrip("/")
    if not base:
        return ""
    try:
        parts = urlsplit(base)
    except ValueError:                                           # 例如残缺的 IPv6 字面量
        raise HTTPException(400, "接口地址格式不正确，应形如 https://api.example.com/v1")
    if parts.scheme.lower() != "https":
        raise HTTPException(400, "接口地址必须以 https:// 开头")
    if not _LLM_BASE_RE.match(base):
        raise HTTPException(400, "接口地址格式不正确，应形如 https://api.example.com/v1")
    try:
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:                                           # 端口超出 0–65535
        raise HTTPException(400, "接口地址的端口不正确")
    if not host:
        raise HTTPException(400, "接口地址缺少主机名")
    if (port is not None and not 1 <= port <= 65535) or port == 0:
        raise HTTPException(400, "接口地址的端口不正确")
    if _host_is_internal(host):
        raise HTTPException(400, "接口地址不能指向本机、内网或云服务的内部接口")
    return base


def _norm_base(value: str) -> str:
    """判断「是不是系统默认地址」用：协议和主机不分大小写，去掉末尾斜杠。"""
    try:
        parts = urlsplit((value or "").strip())
        host = (parts.hostname or "").lower()
        netloc = f"{host}:{parts.port}" if parts.port else host
        return f"{parts.scheme.lower()}://{netloc}{parts.path.rstrip('/')}"
    except ValueError:                                           # 端口等字段非法
        return (value or "").strip().rstrip("/").lower()


def _is_default_base(base: str) -> bool:
    return _norm_base(base or settings.llm_api_base) == _norm_base(settings.llm_api_base)


def _apply_key_input(value, current: str) -> str:
    """llm_api_key 的取值：空串或占位符 ****** = 保持不变；其他非空字符串 = 换成新的。"""
    if value is None:
        return current
    if not isinstance(value, str):
        raise HTTPException(400, "API Key 必须是字符串")
    key = value.strip()
    if not key or key == _KEY_PLACEHOLDER:
        return current
    if len(key) > 256:
        raise HTTPException(400, "API Key 过长（最多 256 个字符）")
    return key


def _resolve_llm_conf(current: dict, base_in, key_in, model_in, *, clear_key: bool = False) -> dict:
    """把「本次提交的（没传的是 None）/ 已保存的 / 系统默认的」合成一份最终配置。保存和测试共用这一套规则。"""
    base = validate_llm_base(base_in) if base_in is not None else current["llm_api_base"]
    model = (model_in or "").strip() if model_in is not None else current["llm_model"]
    if len(model) > 64:
        raise HTTPException(400, "模型名最多 64 个字符")
    # clear_key：先清掉已有的 Key；如果本次又带了新 Key，以新 Key 为准
    key = _apply_key_input(key_in, "" if clear_key else current["llm_api_key"])
    if not _is_default_base(base) and not key:
        # 自定义地址 + 没有 Key：绝不能把系统的 Key 发过去
        raise HTTPException(400, _CUSTOM_BASE_NEEDS_KEY)
    return {"llm_api_base": "" if _is_default_base(base) else base, "llm_api_key": key, "llm_model": model}


# ----------------------------- 资料 / 密码 -----------------------------
@router.get("/profile")
def get_profile(user: User = Depends(get_current_user)):
    return {
        "id": user.id,
        "username": user.username,
        "nickname": user.nickname,
        "email": user.email,
        "avatar": user.avatar,
        "is_demo": user.username in DEMO_USERNAMES,
        "created_at": user.created_at.isoformat() if user.created_at else "",
    }


@router.patch("/profile")
def update_profile(body: ProfileIn, user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    sent = body.model_dump(exclude_unset=True)
    if "nickname" in sent:
        nickname = (sent["nickname"] or "").strip()
        if len(nickname) > 32:
            raise HTTPException(400, "昵称最多 32 个字符")
        if nickname:
            user.nickname = nickname                   # 传空 = 不改（昵称在界面上不能是空的）
    if "email" in sent:
        email = (sent["email"] or "").strip()
        if email and not is_valid_email(email):
            raise HTTPException(400, "邮箱格式不正确")
        user.email = email                             # 传空 = 清空
    if "avatar" in sent and sent["avatar"]:
        avatar = sent["avatar"]
        # 限制 base64 头像大小（约 500KB）
        if len(avatar) > 700000:
            raise HTTPException(400, "头像过大，请使用更小的图片")
        if not _AVATAR_RE.match(avatar) and not re.match(r"^#[0-9a-fA-F]{3,8}$", avatar):
            raise HTTPException(400, "头像必须是图片的 base64 数据")
        user.avatar = avatar
    db.commit()
    return {"ok": True, "nickname": user.nickname, "avatar": user.avatar, "email": user.email}


@router.post("/password")
def change_password(body: PasswordIn, user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    if not body.old_password or not body.new_password:
        raise HTTPException(400, "原密码和新密码不能为空")
    if not verify_password(body.old_password, user.password_hash):
        raise HTTPException(401, "原密码不正确")
    if not 8 <= len(body.new_password) <= 64:
        raise HTTPException(400, "新密码长度需为 8–64 位")
    user.password_hash = hash_password(body.new_password)
    db.commit()
    return {"ok": True}


# ----------------------------- 设置 -----------------------------
@router.get("/settings")
def get_settings(user: User = Depends(get_current_user)):
    return _settings_view(_merge_settings(user))


@router.patch("/settings")
def update_settings(body: dict = Body(...), user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    current = _merge_settings(user)
    changes: dict = {}
    for key in ("theme", "font_size"):
        if key in body:
            value = body[key]
            if not isinstance(value, str) or not _PREF_VALUE_RE.match(value.strip()):
                raise HTTPException(400, f"{_KEY_LABELS[key]}的取值不正确")
            changes[key] = value.strip()
    for key in ("notify_ddl", "notify_review", "notify_sound"):
        if key in body:
            if not isinstance(body[key], bool):
                raise HTTPException(400, f"{_KEY_LABELS[key]}开关必须是开 / 关")
            changes[key] = body[key]
    if body.get("clear_webhook") is True:
        changes["webhook_url"] = ""
    elif "webhook_url" in body:
        val = body["webhook_url"]
        if not isinstance(val, str):
            raise HTTPException(400, "推送地址必须是字符串")
        if val.strip() and val.strip() != _KEY_PLACEHOLDER:
            changes["webhook_url"] = validate_webhook_url(val)
        elif not val.strip():
            changes["webhook_url"] = ""
    # 只在这次提交碰到模型配置时才重新校验它（只改主题的请求不该被以前留下的模型配置挡住）
    if any(k in body for k in ("llm_api_base", "llm_api_key", "llm_model", "clear_llm_key")):
        for key, label in (("llm_api_base", "接口地址"), ("llm_model", "模型名")):
            if body.get(key) is not None and not isinstance(body[key], str):
                raise HTTPException(400, f"{label}必须是字符串")
        changes.update(_resolve_llm_conf(current, body.get("llm_api_base"), body.get("llm_api_key"),
                                         body.get("llm_model"), clear_key=body.get("clear_llm_key") is True))
    # 只覆盖提交过的键；以前存下的其他键原样保留
    user.settings = json.dumps({**user.settings_dict(), **changes}, ensure_ascii=False)
    db.commit()
    return {"ok": True, "settings": _settings_view(_merge_settings(user))}


# ----------------------------- 测试模型配置 -----------------------------
def _http_client() -> httpx.AsyncClient:
    # 不跟随重定向：否则校验过的地址可以用一个 302 把带着 Key 的请求带到别处
    return httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=10.0), follow_redirects=False)


def _probe_message(resp: httpx.Response) -> str:
    """把接口的失败归成几类说人话。不回显对方的响应体（里面可能带着 Key）。"""
    code = resp.status_code
    if code in (401, 403):
        return f"接口拒绝了请求（HTTP {code}）：通常是 API Key 不正确、已失效，或没有权限使用这个模型。"
    if code == 402:
        return "接口提示余额不足（HTTP 402）：请到服务商处充值后再试。"
    if code == 404:
        return "接口返回 404：接口地址不正确（一般要以 /v1 结尾），或者模型名不存在。"
    if code in (400, 422):
        return f"接口拒绝了请求（HTTP {code}）：通常是模型名不正确，或该模型不支持这种调用方式。"
    if code == 429:
        return "接口限流或额度不足（HTTP 429）：请稍后再试，或检查账户额度。"
    if code in (408, 504):
        return f"接口响应超时（HTTP {code}）：请稍后再试。"
    if 300 <= code < 400:
        return f"接口返回了重定向（HTTP {code}）：请填写最终的接口地址。"
    if code >= 500:
        return f"模型服务暂时不可用（HTTP {code}）：请稍后再试。"
    return f"接口返回了意外的状态码（HTTP {code}）。"


async def _probe_llm(base: str, key: str, model: str) -> dict:
    """向 <base>/chat/completions 发一条最小的对话请求，返回 {ok, latency_ms, model, message}。"""
    started = time.perf_counter()
    payload = {"model": model, "max_tokens": 16, "stream": False,
               "messages": [{"role": "user", "content": "你好，请只回复“收到”。"}]}

    def done(ok: bool, message: str) -> dict:
        return {"ok": ok, "latency_ms": int((time.perf_counter() - started) * 1000),
                "model": model, "message": message}

    try:
        async with _http_client() as client:
            resp = await client.post(f"{base.rstrip('/')}/chat/completions", json=payload,
                                     headers={"Authorization": f"Bearer {key}"})
    except httpx.TimeoutException:
        return done(False, "连接超时（20 秒内没有响应）：请检查接口地址和网络，或稍后再试。")
    except Exception as exc:  # noqa: BLE001 — 连不上、证书不对、地址非法……都只告诉用户「连不上」
        # 日志里只记异常类型和主机名，不记请求头（里面有 Key）
        logger.warning("test-llm 连接失败：%s host=%s", type(exc).__name__, urlsplit(base).hostname)
        return done(False, "无法连接到接口地址：请确认地址正确、以 https:// 开头，且服务器能访问它。")
    if resp.status_code != 200:
        logger.warning("test-llm 被拒绝：HTTP %s host=%s", resp.status_code, urlsplit(base).hostname)
        return done(False, _probe_message(resp))
    try:
        content = (resp.json().get("choices") or [{}])[0].get("message", {}).get("content")
        if isinstance(content, list):                 # 少数接口返回内容块
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    except (ValueError, AttributeError, IndexError, TypeError):
        return done(False, "接口返回了 200，但不是标准的对话格式，请确认这是 OpenAI 兼容的接口地址。")
    text = (content or "").strip()
    reply = f"，模型回复：{text[:30]}" if text else "（模型没有返回文本，可能是推理模型把额度用在了思考上）"
    return done(True, f"连接成功{reply}")


@router.post("/settings/test-llm")
async def test_llm(body: TestLlmIn, user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """用「本次提交的 → 指定配置档 / 已保存的 → 系统默认的」配置发一次最小请求。按用户限流。"""
    enforce(get_limiter("test-llm", 10), f"user:{user.id}")
    stored = user.settings_dict()
    if body.provider_id.strip():
        prov = next((p for p in _raw_providers(stored) if p["id"] == body.provider_id.strip()), None)
        if prov is None:
            raise HTTPException(404, "未找到该模型服务商配置")
        base_in = body.llm_api_base.strip() or prov["api_base"]
        base = validate_llm_base(base_in)
        key = _apply_key_input(body.llm_api_key or None, prov["api_key"])
        if not _is_default_base(base) and not key:
            raise HTTPException(400, _CUSTOM_BASE_NEEDS_KEY)
        model = (body.llm_model or "").strip() or (prov["models"][0] if prov["models"] else "") or settings.llm_model
        return await _probe_llm(base or settings.llm_api_base, key or settings.llm_api_key, model)
    current = _merge_settings(user)
    conf = _resolve_llm_conf(current, body.llm_api_base or None, body.llm_api_key or None,
                             body.llm_model or None)
    base = conf["llm_api_base"] or settings.llm_api_base
    key = conf["llm_api_key"]
    if not key:
        # 系统的 Key 只在地址就是系统默认地址时才用（上面已保证：不是默认地址就一定有用户自己的 Key）
        if not settings.llm_api_key:
            return {"ok": False, "latency_ms": 0, "model": conf["llm_model"] or settings.llm_model,
                    "message": "还没有可用的 API Key：请填写你自己的 Key，或请管理员配置系统的 Key。"}
        key = settings.llm_api_key
    return await _probe_llm(base, key, conf["llm_model"] or settings.llm_model)


# ----------------------------- 多服务商模型配置管理（类似 ZCode） -----------------------------
@router.get("/providers")
def list_providers(user: User = Depends(get_current_user)):
    """获取当前用户保存的所有模型服务商配置档、当前激活项与常用预设（Key 严格脱敏）。"""
    return _providers_state(user)


@router.post("/providers")
def upsert_provider(body: ProviderUpsertIn, user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    """新增或更新一个模型服务商配置档；自定义地址必须自带 Key 且严格防 SSRF。"""
    stored = user.settings_dict()
    providers = _raw_providers(stored)
    base = validate_llm_base(body.api_base)
    if not base:
        raise HTTPException(400, "请填写以 https:// 开头的接口地址")
    name = body.name.strip()[:40]
    if not name:
        raise HTTPException(400, "请填写服务商名称")

    models = list(dict.fromkeys(m.strip()[:64] for m in body.models if isinstance(m, str) and m.strip()))
    models = models[:_MAX_MODELS_PER_PROVIDER]
    if not models:
        raise HTTPException(400, "请至少填写或拉取 1 个模型名称")
    vision_model = body.vision_model.strip()[:64]

    pid = body.id.strip()
    existing = next((p for p in providers if p["id"] == pid), None) if pid else None
    if existing is None and len(providers) >= _MAX_PROVIDERS:
        raise HTTPException(400, f"最多保存 {_MAX_PROVIDERS} 个服务商配置，请先删除不用的配置")

    key = _apply_key_input(body.api_key, existing["api_key"] if existing else "")
    if not key:
        raise HTTPException(400, "请填写该服务商的 API Key")

    entry = {
        "id": existing["id"] if existing else f"p_{secrets.token_hex(4)}",
        "name": name,
        "api_base": base,
        "api_key": key,
        "models": models,
        "vision_model": vision_model,
    }
    if existing is not None:
        providers = [entry if p["id"] == entry["id"] else p for p in providers]
    else:
        providers.append(entry)

    stored["llm_providers"] = providers
    if body.activate:
        stored["active_provider_id"] = entry["id"]
        cur_m = str(stored.get("active_model") or "").strip()
        stored["active_model"] = cur_m if cur_m in models else models[0]
    elif stored.get("active_provider_id") == entry["id"]:
        if str(stored.get("active_model") or "").strip() not in models:
            stored["active_model"] = models[0]
    user.settings = json.dumps(stored, ensure_ascii=False)
    db.commit()
    return {"ok": True, "provider": _provider_view(entry), **_providers_state(user)}


@router.delete("/providers/{provider_id}")
def delete_provider(provider_id: str, user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    """删除一个已保存的服务商配置档；若正处于激活态则自动切回系统默认。"""
    stored = user.settings_dict()
    providers = _raw_providers(stored)
    kept = [p for p in providers if p["id"] != provider_id]
    if len(kept) == len(providers):
        raise HTTPException(404, "未找到该服务商配置")
    stored["llm_providers"] = kept
    if stored.get("active_provider_id") == provider_id:
        stored["active_provider_id"] = ""
        stored["active_model"] = ""
    user.settings = json.dumps(stored, ensure_ascii=False)
    db.commit()
    return {"ok": True, **_providers_state(user)}


@router.post("/providers/activate")
def activate_provider(body: ProviderActivateIn, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """一键切换当前生效的服务商与模型（支持对话页顶栏原地切换）。"""
    stored = user.settings_dict()
    pid = body.provider_id.strip()
    model = body.model.strip()[:64]
    if not pid:
        # 切回系统默认通道：若传了模型名，仅允许系统配置的模型或留空（自动）
        sys_models = _system_llm_info()["models"]
        if model and not stored.get("llm_api_key") and sys_models and model not in sys_models:
            raise HTTPException(400, "系统默认通道仅支持切换系统预设的模型")
        stored["active_provider_id"] = ""
        stored["active_model"] = model
    else:
        providers = _raw_providers(stored)
        prov = next((p for p in providers if p["id"] == pid), None)
        if prov is None:
            raise HTTPException(404, "未找到该模型服务商配置")
        if not prov["api_key"]:
            raise HTTPException(400, "该服务商尚未填写 API Key")
        stored["active_provider_id"] = pid
        if model:
            if model not in prov["models"] and len(prov["models"]) < _MAX_MODELS_PER_PROVIDER:
                prov["models"].append(model)
                stored["llm_providers"] = providers
            stored["active_model"] = model
        else:
            stored["active_model"] = prov["models"][0] if prov["models"] else ""
    user.settings = json.dumps(stored, ensure_ascii=False)
    db.commit()
    return {"ok": True, **_providers_state(user)}


@router.post("/providers/fetch-models")
async def fetch_provider_models(body: FetchModelsIn, user: User = Depends(get_current_user)):
    """调用 OpenAI 兼容的 GET <api_base>/models 自动拉取可用模型列表（限流 + 防 SSRF + 禁重定向）。"""
    enforce(get_limiter("fetch-models", 10), f"user:{user.id}")
    stored = user.settings_dict()
    prov = next((p for p in _raw_providers(stored) if p["id"] == body.provider_id.strip()), None) \
        if body.provider_id.strip() else None
    raw_base = body.api_base.strip() or (prov["api_base"] if prov else "")
    base = validate_llm_base(raw_base)
    if not base:
        raise HTTPException(400, "请先填写以 https:// 开头的 API Base URL")
    key = _apply_key_input(body.api_key or None, prov["api_key"] if prov else "")
    if not key:
        raise HTTPException(400, "请先填写 API Key 再拉取模型列表")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=8.0), follow_redirects=False) as client:
            resp = await client.get(f"{base.rstrip('/')}/models", headers={"Authorization": f"Bearer {key}"})
    except httpx.TimeoutException:
        return {"ok": False, "models": [], "message": "拉取模型列表超时，可直接手动填写模型名"}
    except Exception as exc:  # noqa: BLE001
        logger.warning("fetch-models 连接失败：%s host=%s", type(exc).__name__, urlsplit(base).hostname)
        return {"ok": False, "models": [], "message": "无法连接到接口地址，请确认地址正确或手动填写模型名"}
    if resp.status_code != 200:
        logger.warning("fetch-models 返回 HTTP %s host=%s", resp.status_code, urlsplit(base).hostname)
        return {"ok": False, "models": [], "message": _probe_message(resp)}
    try:
        payload = resp.json()
        raw_list = payload.get("data") if isinstance(payload, dict) else payload
        ids = sorted({
            str(item.get("id") if isinstance(item, dict) else item).strip()[:64]
            for item in (raw_list or [])
            if (isinstance(item, dict) and item.get("id")) or isinstance(item, str)
        })
        ids = [m for m in ids if m][:120]
    except (ValueError, TypeError, AttributeError):
        return {"ok": False, "models": [], "message": "接口返回格式不是标准 /models 列表，请手动填写模型名"}
    if not ids:
        return {"ok": False, "models": [], "message": "接口未返回可用模型，请手动填写模型名"}
    return {"ok": True, "models": ids, "message": f"已拉取 {len(ids)} 个可用模型"}


@router.post("/settings/test-webhook")
async def test_webhook(body: TestWebhookIn, user: User = Depends(get_current_user)):
    """向提交的或已保存的 Webhook 地址发一条测试提醒（按用户限流，防滥用与 SSRF）。"""
    enforce(get_limiter("test-webhook", 10), f"user:{user.id}")
    current = _merge_settings(user)
    raw = body.webhook_url.strip()
    url = validate_webhook_url(raw) if raw else current["webhook_url"]
    if not url:
        return {"ok": False, "latency_ms": 0, "platform": "",
                "message": "请先填写飞书 / 钉钉 / 企业微信 / Server酱等 https:// 推送地址"}
    return await send_webhook(
        url,
        "推送通道测试成功",
        "这是一条来自知南·Echo 的测试提醒。DDL 截止前与每日复习安排都会自动同步到这里。",
    )


# ----------------------------- 清除对话历史 / 注销账号 -----------------------------
# 用户名下带 user_id 的全部数据表，注销时按这个顺序删除（先子后父）
_OWNED_MODELS = (Chunk, Notification, ReviewTask, Exam, DDL, ChatMessage, ChatSession, DocumentFile, Course)


def _delete_checkpoints(user_id: int) -> None:
    """删掉这个用户所有会话在 LangGraph checkpoint 库里的状态（thread_id 形如 "<user_id>:<session_id>"）。"""
    # 路径与 agent/checkpoint.py 保持一致：数据目录下的 checkpoints.db
    path = os.path.join(settings.data_dir, "checkpoints.db")
    if not os.path.isfile(path):
        return

    def run() -> None:
        with contextlib.closing(sqlite3.connect(path, timeout=10)) as conn:
            with conn:                                              # 事务：全部删完才提交
                tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
                for table in tables:
                    columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
                    if "thread_id" not in columns:
                        continue
                    conn.execute(f'DELETE FROM "{table}" WHERE thread_id LIKE ?', [f"{user_id}:%"])

    try:
        run()
    except sqlite3.Error:
        logger.exception("删除用户 %d 的对话 checkpoint 失败", user_id)
        raise HTTPException(503, "对话记录正忙，请稍后再试")


def _unlink_stored(path: str) -> None:
    """只删数据目录 uploads/ 之内的文件：stored_path 是数据库里的字符串，不能让它指哪删哪。"""
    try:
        root = os.path.realpath(os.path.join(settings.data_dir, "uploads"))
        real = os.path.realpath(path)
        if path and os.path.commonpath([root, real]) == root and os.path.isfile(real):
            os.unlink(real)
    except (OSError, ValueError):                   # ValueError：不同盘符等情况下 commonpath 会抛
        logger.warning("删除上传文件失败：%s", path, exc_info=True)


def _purge_user_rows(db: Session, user: User) -> None:
    """删掉用户名下的全部数据行，再删用户本身。一个事务里完成，中途失败整体回滚。"""
    for model in _OWNED_MODELS:
        db.query(model).filter(model.user_id == user.id).delete(synchronize_session=False)
    db.expire_all()                                 # 上面的批量删除不走会话，清掉缓存的对象再删用户
    db.delete(user)
    db.commit()


@router.delete("/chat-history")
async def delete_chat_history(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """清除这个用户的全部对话（会话、消息、智能体的多轮记忆）。"""
    await asyncio.to_thread(_delete_checkpoints, user.id)
    db.query(ChatMessage).filter_by(user_id=user.id).delete(synchronize_session=False)
    db.query(ChatSession).filter_by(user_id=user.id).delete(synchronize_session=False)
    db.commit()
    return {"ok": True}


@router.delete("/account")
async def delete_account(body: DeleteAccountIn, user: User = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    """注销：删除账号及其名下的全部数据（课程与资料文件、DDL、复习计划、通知、对话、向量、上传的原始文件）。"""
    if not verify_password(body.password, user.password_hash):
        raise HTTPException(400, "密码不正确")
    user_id, username = user.id, user.username
    files = db.query(DocumentFile.id, DocumentFile.stored_path).filter_by(user_id=user_id).all()
    # 顺序：先做可能失败的（checkpoint 库、向量库），都成功了再删业务数据；文件系统清理放最后，失败只记日志
    await asyncio.to_thread(_delete_checkpoints, user_id)
    for file_id, _ in files:
        vector_store.remove_file(user_id, file_id)
    _purge_user_rows(db, user)
    for _, stored_path in files:
        _unlink_stored(stored_path or "")
    shutil.rmtree(os.path.join(settings.data_dir, "uploads", str(user_id)), ignore_errors=True)
    logger.info("账号 %s（id=%d）已注销，名下 %d 份资料已删除", username, user_id, len(files))
    return {"ok": True}


@router.post("/reset-demo")
async def reset_demo(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """演示账号专用：一键清空当前演示账号全部变更并恢复为初始全学期演示数据。"""
    if user.username not in DEMO_USERNAMES:
        raise HTTPException(403, "仅预置演示账号支持恢复演示初始数据")
    enforce(get_limiter("reset-demo", 10), f"user:{user.id}")
    await asyncio.to_thread(_delete_checkpoints, user.id)
    summary = await reset_demo_account(db, user, data_dir=settings.data_dir)
    logger.info("演示账号 %s（id=%d）已重置为初始演示数据：%s", user.username, user.id, summary)
    return {"ok": True, "summary": summary}
