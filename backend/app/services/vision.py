"""Read screenshots with the current chat model using its OpenAI-compatible endpoint."""
from __future__ import annotations

import base64
import calendar
import logging
from datetime import datetime, timedelta

import httpx

from ..config import settings
from .dateparse import invalid_date, parse_datetime
from .llm import LLMService, _resolve

logger = logging.getLogger("zhinan.vision")

_WEEKDAYS = "一二三四五六日"
_UNREADABLE_HINTS = (
    "看不到图片", "无法查看图片", "无法查看该图片", "无法读取图片", "无法识别图片",
    "不支持图片", "不能查看图片", "无法直接查看", "请提供图片", "请提供文字",
    "cannot view", "cannot see the image", "unable to view", "unable to see",
    "don't have the ability to view", "do not have the ability to view",
)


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
        "1. text 字段如实抄录截图中的关键文字。遇到考试改期时，请保留课程名、改期字样以及新旧日期。看不到图片或无法读取时，返回 readable=false、空 text 和空 items。\n"
        "2. items 中每条任务包含：title（简洁任务名，≤40字）、due_at（YYYY-MM-DD HH:MM，只说了日期没说几点按 23:59）、"
        "course（课程名，不确定则留空）、priority（high/medium/low）、detail（原句摘录）。\n"
        "3. 不要编造截图中没有的截止时间；相对日期必须依据【当前时间】精确换算。\n"
        '请只输出合法 JSON：{"readable": true, "text": "...", "items": [{"title": "...", "due_at": "YYYY-MM-DD HH:MM", '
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
    key, base, model = _resolve(**{name: (user_opts or {}).get(name) for name in ("model", "api_key", "api_base")})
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
        async with httpx.AsyncClient(timeout=min(settings.llm_timeout_seconds, 20), follow_redirects=False) as client:
            resp = await client.post(
                f"{base.rstrip('/')}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {key}"},
            )
    except Exception as exc:  # noqa: BLE001 — 网络或超时错误交由调用方回退 PaddleOCR
        logger.warning("当前模型识图请求失败：%s", type(exc).__name__)
        return None
    if resp.status_code != 200:
        logger.warning("当前模型识图返回 HTTP %s，回退 OCR", resp.status_code)
        return None
    try:
        choice = (resp.json().get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content")
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    except (ValueError, AttributeError, IndexError, TypeError):
        return None
    parsed = LLMService._loads(content) if isinstance(content, str) else None
    if not isinstance(parsed, dict) or parsed.get("readable") is False:
        return None
    raw_text = parsed.get("text")
    text = raw_text.strip() if isinstance(raw_text, str) else ""
    raw_items = parsed.get("items") if isinstance(parsed.get("items"), list) else []
    items = [c for raw in raw_items[:20] if (c := _normalize_candidate(raw, now)) is not None]
    if not items and text and len(text) < 120 and any(h in text.lower() for h in _UNREADABLE_HINTS):
        return None
    return {"text": text, "items": items} if text or items else None
