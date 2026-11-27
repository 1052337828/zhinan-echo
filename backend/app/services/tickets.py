"""短时票据：把「需要登录态的接口」变成可以放进 URL 的临时链接。

预览（iframe / img）和下载（a 标签）这类请求带不了 Authorization 头，以前的做法是把登录令牌
直接拼在 URL 里——72 小时有效的令牌会因此进入访问日志、浏览器历史和 Referer。
现在改为：先带登录态换一张票据，票据只能访问指定的那一个路径，10 分钟后失效。
票据只负责认人；这份资源是不是这个人的，仍然由各个接口自己检查。
"""
import hashlib
import hmac
import re
import time

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User
from ..security import get_current_user, get_jwt_secret

TICKET_TTL_SECONDS = 600

# 允许用票据访问的路径：只读的预览 / 下载 / 打印页，别的一律不行
_TICKETABLE = re.compile(r"^/api/files/\d+/(?:preview|slide-preview|download)$|^/api/export/review-print$")


def _sign(secret: str, user_id: int, path: str, exp: int) -> str:
    return hmac.new(secret.encode(), f"{user_id}:{path}:{exp}".encode(), hashlib.sha256).hexdigest()[:32]


def ticketable(path: str) -> bool:
    return bool(_TICKETABLE.match((path or "").split("?")[0]))


def issue_ticket(user_id: int, path: str, ttl: int = TICKET_TTL_SECONDS) -> str:
    """签发一张票据（过期时间.签名）。"""
    exp = int(time.time()) + ttl
    return f"{exp}.{_sign(get_jwt_secret(), user_id, path, exp)}"


def check_ticket(ticket: str, user_id: int, path: str, exp: int) -> bool:
    if exp < time.time():
        return False
    return hmac.compare_digest(ticket, _sign(get_jwt_secret(), user_id, path, exp))


def ticket_url(user_id: int, path: str) -> str:
    """生成可以直接放进 iframe.src / img.src 的链接。u 只是用来找到是哪位用户，不构成认证。"""
    base, _, query = path.partition("?")
    exp = int(time.time()) + TICKET_TTL_SECONDS
    tail = f"&{query}" if query else ""
    return f"{base}?u={user_id}&t={exp}.{_sign(get_jwt_secret(), user_id, base, exp)}{tail}"


def get_user_by_ticket(request: Request, db: Session = Depends(get_db)) -> User:
    """FastAPI 依赖：用 ?u=&t= 票据认证。票据必须是为「当前这个路径」签发给这位用户的。"""
    guess = request.query_params.get("u", "")
    token = request.query_params.get("t", "")
    user = db.get(User, int(guess)) if guess.isdigit() else None
    ok = False
    if user is not None and token and ticketable(request.url.path):
        exp, _, sig = token.partition(".")
        if exp.isdigit():
            ok = check_ticket(sig, user.id, request.url.path, int(exp))
    if not ok:
        raise HTTPException(status_code=401, detail="链接无效或已过期，请刷新页面后重试")
    return user


def get_user_flexible(request: Request, db: Session = Depends(get_db)) -> User:
    """既能用 Authorization 头（fetch 请求），也能用票据（新标签页打开的链接）。"""
    if request.headers.get("Authorization", "").startswith("Bearer ") and not request.query_params.get("t"):
        return get_current_user(request, db)
    return get_user_by_ticket(request, db)
