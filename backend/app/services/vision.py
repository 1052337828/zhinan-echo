"""多模态视觉识图服务：通过 OpenAI Vision 兼容协议直接从群通知截图中提取截止任务。

设计原因：
- 传统本地 PaddleOCR 安装包超过 1GB，且只能吐出无排版碎文本；多模态视觉模型（如 Qwen-VL /
  GLM-4V）零本地重量级依赖，还能结合聊天截图的上下文与发送时间直接提炼结构化 DDL。
- 安全与兜底：模型返回的所有日期、标题、优先级仍在代码层二次校验（绝不把无效/已过去的
  日期当成有效候选）；未配置或调用失败时返回 None，由调用方自动回退到本地 PaddleOCR。
"""
from __future__ import annotations

import base64
import calendar
import logging
from datetime import datetime, timedelta

import httpx

from ..config import settings
from .dateparse import invalid_date, parse_datetime
from .llm import LLMService

logger = logging.getLogger("zhinan.vision")

_WEEKDAYS = "一二三四五六日"


def _vision_conf(user_opts: dict | None = None) -> tuple[str, str, str]:
    """返回 (api_base, api_key, model)；优先用户当前服务商的视觉模型，未配则回退系统配置。"""
    if isinstance(user_opts, dict):
        ubase = str(user_opts.get("api_base") or "").strip().rstrip("/")
        ukey = str(user_opts.get("api_key") or "").strip()
        umodel = str(user_opts.get("model") or "").strip()
        if ubase and ukey and umodel:
            return ubase, ukey, umodel
    model = (settings.vision_model or "").strip()
    if not model:
        return "", "", ""
    key = (settings.vision_api_key or settings.llm_api_key or "").strip()
    if not key:
        return "", "", ""
    base = (settings.vision_api_base or settings.llm_api_base or "").strip().rstrip("/")
    return base, key, model


def vision_available(user_opts: dict | None = None) -> bool:
    """是否已配置可用的多模态视觉模型（系统或当前用户服务商）。"""
    base, key, model = _vision_conf(user_opts)
    return bool(base and key and model)


def _vision_prompt(now: datetime) -> str:
    today = now.date()
    next_mon = today + timedelta(days=(7 - today.weekday()) % 7 or 7)
    next_week = "、".join(
        f"周{_WEEKDAYS[i]} {(next_mon + timedelta(days=i)):%Y-%m-%d}" for i in range(7)
    )
    month_end = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    return (
        "你是一名大学生学习助手。请阅读这张课程群通知/作业截图，提取所有包含截止时间的学习任务。\n"
        f"【当前时间】{now:%Y-%m-%d %H:%M}（星期{_WEEKDAYS[now.weekday()]}）｜"
        f"下周：{next_week}｜本月底：{month_end:%Y-%m-%d}\n"
        "要求：\n"
        "1. text 字段如实抄录截图中的关键文字（若图中没有任何文字，text 为空字符串，items 为空列表）。\n"
        "2. items 中每条任务包含：title（简洁任务名，≤40字）、due_at（YYYY-MM-DD HH:MM，只说了日期没说几点按 23:59）、"
        "course（课程名，不确定则留空）、priority（high/medium/low）、detail（原句摘录）。\n"
        "3. 不要编造截图中没有的截止时间；相对日期必须依据【当前时间】精确换算。\n"
        '请只输出合法 JSON：{"text": "...", "items": [{"title": "...", "due_at": "YYYY-MM-DD HH:MM", '
        '"course": "", "priority": "medium", "detail": "..."}]}'
    )


def _normalize_candidate(raw: dict, now: datetime) -> dict | None:
    """对视觉模型给出的单条候选做代码层校验，与文本提取候选格式保持一致。"""
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title") or "").strip()[:60]
    due_raw = str(raw.get("due_at") or "").strip()
    detail = str(raw.get("detail") or "").strip()[:300]
    course = str(raw.get("course") or "").strip()[:40]
    prio = str(raw.get("priority") or "medium").strip().lower()
    if prio not in ("high", "medium", "low"):
        prio = "high" if any(k in title for k in ("考试", "期末", "期中", "答辩", "测验")) else "medium"
    if not title and not due_raw:
        return None

    due: datetime | None = None
    bad = invalid_date(due_raw, now) or invalid_date(detail, now)
    if not bad and due_raw:
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                due = datetime.strptime(due_raw[:len(fmt) + 2].strip(), fmt)
                if fmt == "%Y-%m-%d":
                    due = due.replace(hour=23, minute=59)
                break
            except ValueError:
                continue
        if due is None:
            parsed = parse_datetime(due_raw, now)
            if parsed:
                due = parsed[0]
    if bad:
        return {
            "title": title or "未命名任务", "due_at": "", "detail": detail or due_raw,
            "priority": prio, "course": course, "source": "ocr",
            "invalid": f"日历上不存在 {bad}", "stale": False, "year_rolled": False,
        }
    if due is None:
        return None
    return {
        "title": title or "学习任务",
        "due_at": due.strftime("%Y-%m-%d %H:%M"),
        "detail": detail,
        "priority": prio,
        "course": course,
        "source": "ocr",
        "invalid": "",
        "stale": due < now,
        "year_rolled": False,
    }


async def extract_ddl_from_image(
    image_bytes: bytes,
    mime: str = "image/png",
    *,
    now: datetime | None = None,
    user_opts: dict | None = None,
) -> dict | None:
    """调用多模态视觉模型解析截图，返回 {"text": str, "items": list[dict]}；未启用或失败返回 None。"""
    base, key, model = _vision_conf(user_opts)
    if not (base and key and model):
        return None
    now = now or datetime.now()
    b64 = base64.b64encode(image_bytes).decode("ascii")
    payload = {
        "model": model,
        "temperature": 0.1,
        "max_tokens": 1200,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _vision_prompt(now)},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ],
            }
        ],
    }
    try:
        async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds, follow_redirects=False) as client:
            resp = await client.post(
                f"{base}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {key}"},
            )
    except Exception as exc:  # noqa: BLE001 — 网络或超时错误交由调用方回退 PaddleOCR
        logger.warning("视觉模型识图请求失败：%s", type(exc).__name__)
        return None
    if resp.status_code != 200:
        logger.warning("视觉模型返回 HTTP %s，回退 OCR", resp.status_code)
        return None
    try:
        choice = (resp.json().get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content")
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    except (ValueError, AttributeError, IndexError, TypeError):
        return None
    parsed = LLMService._loads(content or "")
    if not isinstance(parsed, dict):
        return None
    text = str(parsed.get("text") or "").strip()
    raw_items = parsed.get("items") if isinstance(parsed.get("items"), list) else []
    items = [c for raw in raw_items[:20] if (c := _normalize_candidate(raw, now)) is not None]
    return {"text": text, "items": items}
