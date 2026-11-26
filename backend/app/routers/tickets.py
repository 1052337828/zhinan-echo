"""票据接口：带登录态换取可以放进 URL 的短时链接（预览 / 下载 / 打印页）。"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User
from ..security import get_current_user
from ..services.tickets import ticket_url, ticketable

router = APIRouter(prefix="/api/tickets", tags=["tickets"])


class TicketIn(BaseModel):
    paths: list[str] = Field(default_factory=list, max_length=50)


@router.post("")
def make_tickets(body: TicketIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """为一批路径签发票据链接。不在允许范围内的路径不会出现在返回里。"""
    return {"urls": {p: ticket_url(user.id, p) for p in body.paths if ticketable(p)}}
