"""对话路由：智能体主入口（普通接口 + 流式接口）+ 会话历史。"""
import asyncio
import json
import logging
import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ..agent.graph import run_agent
from ..config import settings
from ..database import SessionLocal, get_db
from ..models import ChatMessage, ChatSession, User
from ..schemas import ChatIn, MessageOut
from ..security import get_current_user

logger = logging.getLogger("zhinan.chat")
router = APIRouter(prefix="/api/chat", tags=["chat"])

HEARTBEAT_SECONDS = 15        # 流式接口在模型或工具长时间没有输出时，定期发一行注释保持连接
RATE_WINDOW_SECONDS = 3600
_turns: dict[int, deque] = defaultdict(deque)   # 每个用户最近一小时发起对话的时间点


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _admit(user_id: int) -> None:
    """每个用户每小时能发起的对话轮数有上限：演示账号是公开的，不能让人拿它无限制地消耗模型额度。"""
    now = time.monotonic()
    queue = _turns[user_id]
    while queue and now - queue[0] > RATE_WINDOW_SECONDS:
        queue.popleft()
    if len(queue) >= settings.chat_rate_limit_per_hour:
        raise HTTPException(status_code=429, detail="这个账号一小时内的对话次数用完了，请稍后再来。")
    queue.append(now)
    if len(_turns) > 5000:                        # 清理长期不活跃的用户的记录
        for uid in [u for u, q in _turns.items() if not q or now - q[-1] > RATE_WINDOW_SECONDS]:
            _turns.pop(uid, None)


def _prepare(db: Session, user: User, body: ChatIn):
    """定位（或新建）会话，取出历史对话，把用户这句话落库。"""
    message = body.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="消息不能为空")
    body.message = message
    session = None
    if body.session_id:
        session = db.query(ChatSession).filter_by(id=body.session_id, user_id=user.id).first()
    if session is None:
        session = ChatSession(user_id=user.id, title=message[:20])
        db.add(session)
        db.commit()

    history = [
        {"role": m.role, "content": m.content}
        for m in db.query(ChatMessage).filter_by(session_id=session.id)
        .order_by(ChatMessage.id.desc()).limit(12).all()
    ][::-1]

    user_msg = ChatMessage(session_id=session.id, user_id=user.id, role="user", content=message)
    db.add(user_msg)
    db.commit()                                  # 用户这句话先落库：即使后面智能体出错，对话记录里也不会缺了它
    return session, history, user_msg


def _finish(db: Session, user: User, session: ChatSession, user_msg: ChatMessage, result: dict) -> ChatMessage:
    assistant_msg = ChatMessage(session_id=session.id, user_id=user.id, role="assistant",
                                content=result["reply"], cards=_dump(result["cards"]),
                                intent=result.get("intent", ""))
    db.add(assistant_msg)
    if session.title == "新的对话":
        session.title = user_msg.content[:20]
    db.commit()
    return assistant_msg


@router.post("", response_model=MessageOut)
async def chat(body: ChatIn, user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    """智能体对话主入口（一次性返回）。等全部完成才响应；想边生成边显示用 /stream。"""
    _admit(user.id)
    session, history, user_msg = _prepare(db, user, body)
    try:
        result = await run_agent(db, user, body.message, history, session_id=session.id)
        assistant_msg = _finish(db, user, session, user_msg, result)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("对话处理失败")
        raise
    return MessageOut(session_id=session.id, user_message_id=user_msg.id,
                      assistant_message_id=assistant_msg.id,
                      reply=result["reply"], cards=result["cards"], intent=result.get("intent", ""))


@router.post("/stream")
async def chat_stream(body: ChatIn, user: User = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    """流式对话：以 SSE 逐步推送执行过程。

    事件类型：
      meta     会话 id 与用户消息 id
      step     智能体开始 / 完成了一个动作（phase: start | end，带可读的 label）
      token    正文的一个片段（边生成边显示）
      cards    工具产生的结构化卡片（不等正文写完就先到）
      confirm  智能体向用户提问，等待回答（下一条消息会作为回答）
      done     本轮结束，reply 是最终完整回复
      error    出错
    """
    _admit(user.id)
    session, history, user_msg = _prepare(db, user, body)
    session_id, user_id, user_msg_id, text = session.id, user.id, user_msg.id, body.message
    db.close()                                    # 后面的处理改用它自己的会话，不再借用请求的
    queue: asyncio.Queue = asyncio.Queue()

    async def produce():
        # 这个任务可能在浏览器断开之后还要跑完（比如模型正做到一半），所以不能依赖请求的数据库会话
        own = SessionLocal()
        try:
            me = own.get(User, user_id)
            queue.put_nowait({"type": "meta", "session_id": session_id, "user_message_id": user_msg_id})
            started = time.monotonic()
            result = await run_agent(own, me, text, history, session_id=session_id, emit=queue.put_nowait)
            assistant_msg = _finish(own, me, own.get(ChatSession, session_id),
                                    own.get(ChatMessage, user_msg_id), result)
            logger.info("对话完成 用户=%s 会话=%s 意图=%s 耗时=%.1fs", user_id, session_id,
                        result.get("intent", ""), time.monotonic() - started)
            queue.put_nowait({"type": "done", "reply": result["reply"], "cards": result["cards"],
                              "intent": result.get("intent", ""), "assistant_message_id": assistant_msg.id})
        except Exception:  # noqa: BLE001
            own.rollback()
            logger.exception("流式对话处理失败")
            queue.put_nowait({"type": "error", "message": "这一步我出了点小问题，请稍后再试一次。"})
        finally:
            own.close()
            queue.put_nowait(None)

    asyncio.create_task(produce())

    async def stream():
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"          # SSE 注释行，客户端忽略，用来防止代理断开空闲连接
                continue
            if event is None:
                break
            yield f"data: {_dump(event)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",               # 让 nginx 不缓冲，事件才能即时到达
    })


@router.get("/sessions")
def sessions(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    items = (db.query(ChatSession).filter_by(user_id=user.id)
             .order_by(ChatSession.updated_at.desc()).limit(50).all())
    return [{"id": s.id, "title": s.title,
             "updated_at": s.updated_at.isoformat() if s.updated_at else ""} for s in items]


@router.get("/sessions/{session_id}/messages")
def messages(session_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    session = db.query(ChatSession).filter_by(id=session_id, user_id=user.id).first()
    if session is None:
        return []
    msgs = db.query(ChatMessage).filter_by(session_id=session_id).order_by(ChatMessage.id).all()
    return [{"id": m.id, "role": m.role, "content": m.content, "cards": m.cards_list(),
             "intent": m.intent, "created_at": m.created_at.isoformat() if m.created_at else ""}
            for m in msgs]


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """删除一段对话：界面上的消息和智能体对这段对话的记忆一起删。"""
    session = db.query(ChatSession).filter_by(id=session_id, user_id=user.id).first()
    if session is None:
        raise HTTPException(status_code=404, detail="对话不存在")
    db.query(ChatMessage).filter_by(session_id=session_id, user_id=user.id).delete(synchronize_session=False)
    db.delete(session)
    db.commit()
    from ..agent.checkpoint import delete_threads
    removed = await delete_threads(f"{user.id}:{session_id}")
    logger.info("用户 %s 删除了对话 %s（同时清理了 %s 条会话状态）", user.id, session_id, removed)
    return {"ok": True}
