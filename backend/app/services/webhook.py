"""多平台 Webhook 手机推送服务（飞书 / 钉钉 / 企业微信 / Server酱微信 / 通用 JSON）。

设计原因：
- 仅靠站内铃铛在关闭网页后无法触达，而大学生很少高频查邮件。
- Webhook 是最轻量、零 App 安装的手机触达方案：用户在「系统设置 → 通知」填入任意
  群机器人或微信推送链接后，DDL 分档提醒与每日复习提醒即可秒推到手机。
- 安全边界：严格防 SSRF（仅放行 https://、屏蔽本机/内网/云元数据地址、禁重定向），
  并且日志与接口回显绝不暴露包含密钥的完整 URL。
"""
from __future__ import annotations

import ipaddress
import logging
import re
import time
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

logger = logging.getLogger("zhinan.webhook")

_WEBHOOK_RE = re.compile(
    r"^https://[A-Za-z0-9.-]+(?::\d{1,5})?(?:/[A-Za-z0-9._~%!$&'()*+,;=:@/?#-]*)?$"
)
_BLOCKED_HOSTS = {"localhost", "metadata.google.internal", "100.100.100.200"}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal")
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _is_internal_host(host: str) -> bool:
    host = host.rstrip(".")
    if host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES):
        return True
    labels = host.split(".")
    if all(label.isdigit() for label in labels):
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return True
        return (
            ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
            or ip.is_multicast or ip.is_unspecified or ip in _CGNAT
        )
    return "." not in host or any(label.isdigit() or label.startswith("0x") for label in labels)


def validate_webhook_url(value: str) -> str:
    """校验用户填写的推送地址；空串表示关闭推送，非法地址直接 400。"""
    url = (value or "").strip()
    if not url:
        return ""
    if len(url) > 512:
        raise HTTPException(400, "推送地址过长（最多 512 个字符）")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise HTTPException(400, "推送地址格式不正确")
    if parts.scheme.lower() != "https":
        raise HTTPException(400, "推送地址必须以 https:// 开头")
    if not _WEBHOOK_RE.match(url):
        raise HTTPException(400, "推送地址包含不允许的字符")
    try:
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        raise HTTPException(400, "推送地址端口不正确")
    if not host or (port is not None and not 1 <= port <= 65535):
        raise HTTPException(400, "推送地址主机或端口不正确")
    if _is_internal_host(host):
        raise HTTPException(400, "推送地址不能指向本机、内网或云服务内部地址")
    return url


def mask_webhook_url(url: str) -> str:
    """给前端展示的脱敏提示：保留协议与主机名，隐藏路径/查询串中的密钥。"""
    url = (url or "").strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        tail = url[-6:] if len(url) > 12 else "****"
        return f"{parts.scheme}://{parts.hostname}/****{tail}"
    except ValueError:
        return "****"


def detect_platform(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if "feishu.cn" in host or "larksuite.com" in host:
        return "飞书机器人"
    if "dingtalk.com" in host:
        return "钉钉机器人"
    if "weixin.qq.com" in host:
        return "企业微信机器人"
    if "ftqq.com" in host or "ft07.com" in host:
        return "Server酱（微信）"
    return "通用 Webhook"


def build_payload(url: str, title: str, body: str) -> tuple[str, dict]:
    """根据目标平台自动组装兼容的消息体，返回 (平台名, JSON payload)。"""
    platform = detect_platform(url)
    full = f"【知南·Echo】{title}\n{body}".strip()
    if platform == "飞书机器人":
        return platform, {"msg_type": "text", "content": {"text": full}}
    if platform in ("钉钉机器人", "企业微信机器人"):
        return platform, {"msgtype": "text", "text": {"content": full}}
    if platform == "Server酱（微信）":
        return platform, {"title": f"【知南·Echo】{title}"[:80], "desp": body}
    return platform, {"app": "知南·Echo", "title": title, "body": body, "text": full}


async def send_webhook(url: str, title: str, body: str) -> dict:
    """向用户配置的 Webhook 发送一条提醒；永不抛出未捕获异常，日志不泄露完整 URL。"""
    started = time.perf_counter()
    try:
        clean = validate_webhook_url(url)
    except HTTPException as exc:
        return {"ok": False, "latency_ms": 0, "platform": "", "message": exc.detail}
    if not clean:
        return {"ok": False, "latency_ms": 0, "platform": "", "message": "未配置推送地址"}
    platform, payload = build_payload(clean, title, body)
    host = (urlsplit(clean).hostname or "").lower()
    try:
        # 禁重定向：防止校验过的域名 302 跳转到内网地址
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0), follow_redirects=False) as client:
            resp = await client.post(clean, json=payload)
    except httpx.TimeoutException:
        logger.warning("Webhook 推送超时 host=%s", host)
        return {"ok": False, "latency_ms": int((time.perf_counter() - started) * 1000),
                "platform": platform, "message": "推送超时（10 秒内无响应），请检查网络或地址"}
    except Exception as exc:  # noqa: BLE001
        logger.warning("Webhook 推送连接失败 %s host=%s", type(exc).__name__, host)
        return {"ok": False, "latency_ms": int((time.perf_counter() - started) * 1000),
                "platform": platform, "message": "无法连接到推送地址，请确认地址正确且公网可达"}
    ms = int((time.perf_counter() - started) * 1000)
    if 200 <= resp.status_code < 300:
        return {"ok": True, "latency_ms": ms, "platform": platform,
                "message": f"已通过「{platform}」发送测试提醒"}
    if 300 <= resp.status_code < 400:
        return {"ok": False, "latency_ms": ms, "platform": platform,
                "message": f"推送地址返回了重定向（HTTP {resp.status_code}），请填写最终接收地址"}
    logger.warning("Webhook 推送被拒绝 HTTP %s host=%s", resp.status_code, host)
    return {"ok": False, "latency_ms": ms, "platform": platform,
            "message": f"推送接口拒绝了请求（HTTP {resp.status_code}），请检查 Webhook 密钥或关键字配置"}
