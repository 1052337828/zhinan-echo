"""日历订阅：每位用户一条保密的 .ics 链接，加到手机日历后 DDL / 考试 / 复习任务自动同步，不用装任何 App。"""
import hmac
import json
import re
import secrets

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import DDL, Exam, ReviewTask, User
from ..security import get_current_user
from ..services.exporter import attachment_headers, export_feed_ics

router = APIRouter(prefix="/api/calendar", tags=["calendar"])

TOKEN_KEY = "calendar_token"
FEED_PATH = "/api/calendar/{}.ics"
# secrets.token_urlsafe(32) 生成的是 43 个字符；明显不像令牌的直接回 404，不去扫库
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")


def _token(user: User) -> str:
    value = user.settings_dict().get(TOKEN_KEY)
    return value if isinstance(value, str) else ""


def _save_token(user: User, token: str | None, db: Session) -> None:
    """令牌和别的偏好一起存在 user.settings 里：读出来、改这一个键、再写回去，不动其他设置。"""
    settings = user.settings_dict()
    if token:
        settings[TOKEN_KEY] = token
    else:
        settings.pop(TOKEN_KEY, None)
    user.settings = json.dumps(settings, ensure_ascii=False)
    db.commit()


def _external_base(request: Request) -> str:
    """订阅链接要能从手机上打开：部署在 nginx 后面时，对外协议以 X-Forwarded-Proto 为准。"""
    forwarded = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
    base = str(request.base_url)
    if forwarded in ("http", "https") and not base.startswith(forwarded + ":"):
        base = forwarded + base[base.index(":"):]
    return base.rstrip("/")


@router.post("/subscribe")
def subscribe(request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    token = _token(user)
    if not token:                                          # 已经有链接的不换：换了，加到手机日历里的旧链接就失效了
        token = secrets.token_urlsafe(32)
        _save_token(user, token, db)
    url = FEED_PATH.format(token)
    return {"url": url, "absolute_url": _external_base(request) + url, "enabled": True}


@router.delete("/subscribe")
def unsubscribe(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    _save_token(user, None, db)                             # 旧链接立刻失效；以后再订阅会拿到一条新链接
    return {"ok": True, "enabled": False}


def _user_for_token(db: Session, token: str) -> User | None:
    """令牌就是凭据。用户量很小，逐个比对即可；用恒定时间比较，不让人从响应快慢猜出前缀。"""
    wanted = token.encode()
    for user in db.query(User).all():
        if hmac.compare_digest(_token(user).encode(), wanted):
            return user
    return None


@router.get("/{token}.ics")
def feed(token: str, db: Session = Depends(get_db)):
    """订阅内容：不需要登录，链接本身就是凭据。只放这位用户自己的待办、考试、没完成的复习日。"""
    if not _TOKEN_RE.match(token):
        return Response(status_code=404)
    user = _user_for_token(db, token)
    if user is None:
        return Response(status_code=404)
    ddls = db.query(DDL).filter(DDL.user_id == user.id, DDL.status == "pending").order_by(DDL.due_at).all()
    exams = db.query(Exam).filter(Exam.user_id == user.id).order_by(Exam.id).all()
    tasks = db.query(ReviewTask).filter(ReviewTask.user_id == user.id).order_by(ReviewTask.id).all()
    return PlainTextResponse(export_feed_ics(ddls, exams, tasks), media_type="text/calendar; charset=utf-8",
                             headers={"Cache-Control": "no-cache",
                                      **attachment_headers("zhinan-echo.ics", inline=True)})
