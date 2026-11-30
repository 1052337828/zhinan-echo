"""对话路由：智能体主入口（普通接口 + 流式接口）+ 会话历史。"""
import asyncio
import base64
import io
import json
import logging
import time
from collections import defaultdict, deque
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from PIL import Image, ImageOps
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from ..agent.graph import run_agent
from ..config import settings
from ..database import SessionLocal, get_db
from ..models import ChatMessage, ChatSession, User
from ..schemas import ChatIn, MessageOut
from ..security import get_current_user
from ..services.exam_change import preview_exam_notice
from .ddl import preview_ocr_image, read_ocr_image
from .files import MAX_FILES_PER_REQUEST, upload_documents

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


def _prepare(db: Session, user: User, body: ChatIn, user_cards: list[dict] | None = None):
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

    user_msg = ChatMessage(session_id=session.id, user_id=user.id, role="user", content=message,
                           cards=_dump(user_cards or []))
    session.updated_at = datetime.now()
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


def _exam_notice_reply(change: dict) -> dict:
    if change["status"] == "preview":
        return {"reply": "找到了已有的考试，请核对改期预览。",
                "cards": [{"type": "exam_change", "data": change}], "intent": "exam_change"}
    return {"reply": change["message"], "cards": [], "intent": "exam_change"}


async def _run_chat(db: Session, user: User, message: str, history: list[dict], **kwargs) -> dict:
    change = preview_exam_notice(db, user.id, message)
    if change is not None:
        return _exam_notice_reply(change)
    return await run_agent(db, user, message, history, **kwargs)


@router.post("", response_model=MessageOut)
async def chat(body: ChatIn, user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    """智能体对话主入口（一次性返回）。等全部完成才响应；想边生成边显示用 /stream。"""
    _admit(user.id)
    session, history, user_msg = _prepare(db, user, body)
    try:
        result = await _run_chat(db, user, body.message, history, session_id=session.id)
        assistant_msg = _finish(db, user, session, user_msg, result)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("对话处理失败")
        raise
    return MessageOut(session_id=session.id, user_message_id=user_msg.id,
                      assistant_message_id=assistant_msg.id,
                      reply=result["reply"], cards=result["cards"], intent=result.get("intent", ""))


def _image_thumbnail(data: bytes) -> str:
    with Image.open(io.BytesIO(data), formats=("JPEG", "PNG")) as image:
        if image.width * image.height > 24_000_000:
            raise HTTPException(400, "图片像素过大，请缩小后重试")
        image.thumbnail((160, 160))
        thumbnail = ImageOps.exif_transpose(image).convert("RGB")
        output = io.BytesIO()
        thumbnail.save(output, format="JPEG", quality=75)
    return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")


@router.post("/attachments")
async def chat_attachments(
    message: str = Form("", max_length=8000), session_id: int | None = Form(None),
    images: list[UploadFile] = File(default=[]), files: list[UploadFile] = File(default=[]),
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    if not images and not files:
        raise HTTPException(400, "请添加图片或文件")
    if len(images) + len(files) > MAX_FILES_PER_REQUEST:
        raise HTTPException(413, f"一次最多发送 {MAX_FILES_PER_REQUEST} 个附件")
    if session_id is not None and not db.query(ChatSession.id).filter_by(id=session_id, user_id=user.id).first():
        raise HTTPException(404, "对话不存在")
    _admit(user.id)

    attachments, image_context, candidates, cards, replies = [], [], [], [], []
    exam_notices = {}
    for image in images:
        item = {"name": image.filename or "截图", "kind": "image"}
        attachments.append(item)
        try:
            data, ext = await read_ocr_image(image)
            item["thumbnail"] = await run_in_threadpool(_image_thumbnail, data)
        except (HTTPException, OSError, ValueError, Image.DecompressionBombError) as exc:
            reason = exc.detail if isinstance(exc, HTTPException) else "文件不是可读取的 JPG / PNG 图片"
            replies.append(f"「{item['name']}」无法识别：{reason}")
            continue
        try:
            preview = await preview_ocr_image(db, user, data, ext)
        except HTTPException as exc:
            replies.append(f"「{item['name']}」无法识别：{exc.detail}")
            continue
        change = preview.get("exam_change")
        if change:
            key = change.get("confirmation", {}).get("revision") or change["message"]
            exam_notices[key] = change
        else:
            image_context.append({"name": item["name"], "text": preview["ocr_text"][:2000]})
            candidates.extend(preview["items"])

    attachments.extend({"name": file.filename or "未命名", "kind": "file"} for file in files)
    body = ChatIn(message=message.strip() or ("识图提取截止时间" if images else "上传文件"),
                  session_id=session_id)
    user_cards = [{"type": "attachments", "data": {"items": attachments}}]
    session, history, user_msg = _prepare(db, user, body, user_cards)
    uploaded = []
    if files:
        results = (await upload_documents(db, user, files))["results"]
        for attachment, result in zip(attachments[len(images):], results):
            if not result["ok"]:
                replies.append(f"「{result['filename']}」：{result['error']}")
                continue
            file = result["file"]
            uploaded.append(file)
            attachment["file_id"] = file["id"]
            if result.get("ddl_hint"):
                cards.append({"type": "ddl_hint", "data": {**result["ddl_hint"], "filename": file["filename"]}})
        if uploaded:
            cards.insert(0, {"type": "files", "data": {"items": [
                {**file, "chunks": file["chunk_count"]} for file in uploaded
            ]}})
            replies.append(f"已入库 {len(uploaded)} 份资料。")

    intent = ""
    text_change = preview_exam_notice(db, user.id, message) if message.strip() else None
    if text_change:
        key = text_change.get("confirmation", {}).get("revision") or text_change["message"]
        exam_notices[key] = text_change
    if exam_notices:
        for change in exam_notices.values():
            result = _exam_notice_reply(change)
            if result["reply"] not in replies:
                replies.append(result["reply"])
            cards.extend(result["cards"])
        intent = "exam_change"
    elif message.strip():
        context = {"已入库文件": [f["filename"] for f in uploaded], "截图": image_context}
        try:
            result = await run_agent(db, user, body.message, history, session_id=session.id,
                                     attachment_context=_dump(context))
            replies.append(result["reply"])
            cards.extend(result["cards"])
            intent = result.get("intent", "")
        except Exception:
            db.rollback()
            logger.exception("处理附带文件的对话失败")
            replies.append("暂时无法处理这条消息，请稍后继续提问。")

    if candidates:
        # 合并多张图片中重复出现的同一任务，再由用户统一核对。
        unique = {(item.get("title"), item.get("due_at"), item.get("course", "")): item for item in candidates}
        cards.append({"type": "ddl_candidates", "data": {"items": list(unique.values())}})
        replies.append(f"从截图识别到 {len(unique)} 条截止任务，核对后可加入看板。")
    elif images and image_context:
        replies.append("截图里没有识别到带有明确截止日期的任务。")

    user_msg.cards = _dump(user_cards)
    result = {"reply": "\n\n".join(filter(None, replies)), "cards": cards, "intent": intent}
    assistant_msg = _finish(db, user, session, user_msg, result)
    return {"session_id": session.id, "user_message_id": user_msg.id, "assistant_message_id": assistant_msg.id,
            "reply": result["reply"], "cards": cards, "attachments": attachments}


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
            result = await _run_chat(own, me, text, history, session_id=session_id, emit=queue.put_nowait)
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
