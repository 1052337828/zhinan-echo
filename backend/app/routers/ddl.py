"""DDL 路由：CRUD + 通知文字「预览 → 确认」提取 + 截图 OCR 识别。"""
import logging
import os
import tempfile
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from ..agent.tools import extract_ddl_candidates, save_ddl_candidates
from ..database import get_db
from ..models import Course, DDL, DocumentFile, Notification, User
from ..security import get_current_user
from ..services import parser
from ..services.advisor import related_files_for_ddl
from ..services.dateparse import relative_days_phrase
from ..services.exam_change import ExamChangeError, ExamChangeIn, confirm_exam_change, preview_exam_notice
from ..services.ingest import get_or_create_course
from ..services.llm import user_llm_options
from ..services.reminders import reset_reminders
from ..services.vision import extract_ddl_from_image

logger = logging.getLogger("zhinan.ddl")

router = APIRouter(prefix="/api/ddl", tags=["ddl"])

_WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
_OCR_EXTS = (".jpg", ".jpeg", ".png")
_OCR_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
_OCR_MAX_BYTES = 10 * 1024 * 1024
_OCR_UNAVAILABLE = (
    "当前模型未能识图，本地文字识别引擎（PaddleOCR）也暂时不可用。"
    "可以直接把通知文字粘贴到「粘贴通知提取」，或在 DDL 看板手动添加。"
)


# ---------------- 请求体 ----------------

def _clean_title(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("标题不能为空")
    if len(value) > 60:
        raise ValueError("标题最多 60 个字")
    return value


class DDLCreateIn(BaseModel):
    title: str = Field(max_length=120)                # 去掉首尾空白后 1–60 字
    detail: str = Field(default="", max_length=2000)
    due_at: datetime
    course_id: int | None = None
    course_name: str | None = Field(default=None, max_length=40)
    priority: Literal["high", "medium", "low"] = "medium"

    @field_validator("title")
    @classmethod
    def _strip_title(cls, value: str) -> str:
        return _clean_title(value)


class DDLPatchIn(BaseModel):
    """没带的字段不改；course_id 明确传 null 表示移出课程；course_name 非空时自动建课或归入同名课程。"""

    title: str | None = Field(default=None, max_length=120)
    detail: str | None = Field(default=None, max_length=2000)
    due_at: datetime | None = None
    priority: Literal["high", "medium", "low"] | None = None
    status: Literal["pending", "done"] | None = None
    course_id: int | None = None
    course_name: str | None = Field(default=None, max_length=40)

    @field_validator("title")
    @classmethod
    def _strip_title(cls, value: str | None) -> str | None:
        return _clean_title(value) if value is not None else None


class CandidateIn(BaseModel):
    """一条候选任务。invalid / stale 是预览时给出的校验结论，前端原样带回来即可。"""

    model_config = ConfigDict(extra="ignore")        # 预览结果里的 year_rolled / duplicate 等直接忽略
    title: str = Field(default="", max_length=200)
    due_at: str = Field(default="", max_length=32)   # YYYY-MM-DD HH:MM
    detail: str = Field(default="", max_length=1000)
    priority: str = Field(default="medium", max_length=16)
    course: str = Field(default="", max_length=40)
    source: Literal["text", "ocr"] = "text"
    invalid: str = Field(default="", max_length=32)
    stale: bool = False


class ExtractIn(BaseModel):
    text: str | None = Field(default=None, min_length=2, max_length=20000)
    items: list[CandidateIn] | None = Field(default=None, max_length=50)
    commit: bool = False


# ---------------- 输出 ----------------

def _out(d: DDL, now: datetime | None = None, *, related_files: list[dict] | None = None) -> dict:
    now = now or datetime.now()
    hours_left = (d.due_at - now).total_seconds() / 3600
    return {
        "id": d.id, "title": d.title, "detail": d.detail,
        "due_at": d.due_at.isoformat(), "course_id": d.course_id,
        "course": d.course.name if d.course else "", "priority": d.priority,
        "status": d.status, "source": d.source,
        "days_left": (d.due_at.date() - now.date()).days,
        "relative": relative_days_phrase(d.due_at, now),
        "weekday": _WEEKDAYS[d.due_at.weekday()],
        "hours_left": round(hours_left, 1),
        "overdue": d.status == "pending" and d.due_at < now,
        "related_files": related_files if related_files is not None else [],
        "created_at": d.created_at.isoformat() if d.created_at else "",
    }


@router.get("")
def list_ddl(status: Literal["pending", "done", "all"] = "pending", user: User = Depends(get_current_user),
             db: Session = Depends(get_db)):
    q = db.query(DDL).filter(DDL.user_id == user.id)
    if status != "all":
        q = q.filter(DDL.status == status)
    rows = q.order_by(DDL.due_at).all()
    # 一次性加载当前用户的资料列表，为每条 DDL 匹配相关课件（避免 N+1 查询）
    user_files = db.query(DocumentFile).filter_by(user_id=user.id).all() if rows else []
    now = datetime.now()
    return {
        "items": [
            _out(d, now, related_files=related_files_for_ddl(db, user.id, d, files=user_files, limit=3))
            for d in rows
        ]
    }


# ---------------- 时间与课程 ----------------

def _naive_local(dt: datetime) -> datetime:
    """归一化时间：带时区的转本地后去掉 tzinfo，与库内 naive local 时间统一。"""
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def _owned_course(db: Session, user: User, course_id: int | None) -> Course | None:
    """course_id 必须是这位用户自己的课程；别人的课程和不存在的一律按「不存在」回答。"""
    if course_id is None:
        return None
    course = db.get(Course, course_id)
    if course is None or course.user_id != user.id:
        raise HTTPException(404, "课程不存在")
    return course


# ---------------- CRUD ----------------

@router.post("")
def create_ddl(body: DDLCreateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    due = _naive_local(body.due_at)
    if due < datetime.now():
        raise HTTPException(400, "截止时间已经过去")
    if body.course_id is not None:
        course = _owned_course(db, user, body.course_id)
    elif (body.course_name or "").strip():
        course = get_or_create_course(db, user.id, body.course_name.strip())
    else:
        course = None
    ddl = DDL(user_id=user.id, course_id=course.id if course else None, title=body.title,
              detail=body.detail, due_at=due, priority=body.priority, source="manual")
    db.add(ddl)
    db.commit()
    return _out(ddl)


@router.patch("/{ddl_id}")
def update_ddl(ddl_id: int, body: DDLPatchIn, user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    ddl = db.get(DDL, ddl_id)
    if ddl is None or ddl.user_id != user.id:
        raise HTTPException(404, "任务不存在")
    changes = body.model_dump(exclude_unset=True)
    if (changes.get("course_name") or "").strip():
        course = get_or_create_course(db, user.id, changes["course_name"].strip())
        ddl.course_id = course.id if course else None
    elif "course_id" in changes:
        course = _owned_course(db, user, changes["course_id"])
        ddl.course_id = course.id if course else None
    if changes.get("title"):
        ddl.title = changes["title"]
    if changes.get("detail") is not None:
        ddl.detail = changes["detail"]
    if changes.get("priority"):
        ddl.priority = changes["priority"]
    if changes.get("due_at") is not None:
        due = _naive_local(changes["due_at"])
        if due != ddl.due_at:                         # 没改时间就不拦：编辑一条已过期任务的标题是允许的
            if due < datetime.now():
                raise HTTPException(400, "截止时间已经过去")
            ddl.due_at = due
            reset_reminders(ddl)                      # 提醒档位按新的截止时间重新核对
    if changes.get("status"):
        reopened = ddl.status == "done" and changes["status"] == "pending"
        ddl.status = changes["status"]
        if reopened:
            reset_reminders(ddl)
        elif ddl.status == "done":                    # 完成了：这条任务之前的提醒不用再标成未读
            db.query(Notification).filter(Notification.user_id == user.id,
                                          Notification.ddl_id == ddl.id).update({"read": True})
    db.commit()
    return _out(ddl)


@router.delete("/{ddl_id}")
def delete_ddl(ddl_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    ddl = db.get(DDL, ddl_id)
    if ddl is None or ddl.user_id != user.id:
        raise HTTPException(404, "任务不存在")
    # 通知表外键指向任务：先把指向它的通知删掉，别留下打不开的提醒
    db.query(Notification).filter(Notification.user_id == user.id,
                                  Notification.ddl_id == ddl_id).delete(synchronize_session=False)
    db.delete(ddl)
    db.commit()
    return {"ok": True}


# ---------------- 从通知文字 / 截图里提取（先预览，确认后再入库） ----------------

def _candidate_due(value: str) -> datetime | None:
    try:
        return datetime.strptime(value[:16], "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def _preview(db: Session, user: User, text: str, source: str) -> tuple[list[dict], int]:
    """识别候选并标上「是不是已经有一样的了」。只读，不写库。返回 (候选, 其中有效的那几条的数量)。"""
    existing = {(d.title, d.due_at) for d in db.query(DDL).filter_by(user_id=user.id).all()}
    items = []
    for it in extract_ddl_candidates(text):
        due = _candidate_due(it["due_at"])
        items.append({**it, "source": source,
                      "duplicate": due is not None and (it["title"], due) in existing})
    valid = sum(1 for it in items if not it["invalid"] and not it["stale"])
    return items, valid


def _preview_message(items: list[dict], valid: int) -> str:
    if valid:
        return f"识别到 {valid} 条截止任务，确认后加入看板"
    if items:
        return "识别到的截止时间无效或已经过去，没有可以添加的任务"
    return "没有识别到包含截止时间的任务，请确认文字里有日期和时间"


@router.post("/extract")
def extract(body: ExtractIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """粘贴通知文字：只带 text 时只预览、不写库；带 items 和 commit=true 时把确认过的候选加入看板。"""
    if body.commit:
        created, skipped = save_ddl_candidates(db, user, [it.model_dump() for it in body.items or []])
        message = f"已添加 {len(created)} 条截止任务"
        if skipped:
            message += "，" + "；".join(skipped)
        if not created:
            message = "没有添加任何任务" + ("：" + "；".join(skipped) if skipped else "")
        return {"items": [_out(d) for d in created], "skipped": skipped,
                "count": len(created), "message": message}
    if body.text is None:
        raise HTTPException(400, "请提供通知文字 text，或提供 commit=true 的 items")
    change = preview_exam_notice(db, user.id, body.text)
    if change is not None:
        return {"items": [], "count": 0, "message": change["message"], "exam_change": change}
    items, valid = _preview(db, user, body.text, "text")
    return {"items": items, "count": valid, "message": _preview_message(items, valid)}


@router.post("/exam-change/confirm")
def apply_exam_notice(body: ExamChangeIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        return confirm_exam_change(db, user.id, body)
    except ExamChangeError as exc:
        db.rollback()
        raise HTTPException(exc.status_code, str(exc)) from exc


def _exam_change_from_ocr(db: Session, user: User, text: str, engine: str) -> dict | None:
    change = preview_exam_notice(db, user.id, text)
    if change is None:
        return None
    return {"items": [], "count": 0, "message": change["message"], "exam_change": change,
            "ocr_text": text, "engine": engine}


# ---------------- 截图 OCR ----------------

def _ocr_engine_ready() -> bool:
    """真正去 import 一次 OCR 引擎：装没装、依赖全不全，只有 import 成功才算可用。"""
    try:
        return parser._ocr_available()
    except Exception:  # noqa: BLE001
        return False


@router.post("/ocr")
async def ocr_ddl(image: UploadFile = File(...), user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    """上传群通知截图，优先使用当前对话模型识图，失败时回退本地 PaddleOCR。
    只预览不写库，用户确认后由 /extract 的 commit 入库。
    """
    data, ext = await read_ocr_image(image)
    result = await preview_ocr_image(db, user, data, ext)
    return {**result, "ocr_text": result["ocr_text"][:1000]}


async def read_ocr_image(image: UploadFile) -> tuple[bytes, str]:
    try:
        ext = os.path.splitext(image.filename or "")[1].lower()
        if ext not in _OCR_EXTS:
            raise HTTPException(400, "请上传 JPG / PNG 图片")
        data = await image.read(_OCR_MAX_BYTES + 1)
        if len(data) > _OCR_MAX_BYTES:
            raise HTTPException(400, "图片不能超过 10MB")
        if not data:
            raise HTTPException(400, "图片是空的")
        return data, ext
    finally:
        await image.close()


async def preview_ocr_image(db: Session, user: User, data: bytes, ext: str) -> dict:
    vres = await extract_ddl_from_image(data, _OCR_MIME[ext], user_opts=user_llm_options(user))
    if vres is not None:
        vtext = vres.get("text", "")
        vitems = vres.get("items") or []
        change = _exam_change_from_ocr(db, user, vtext, "vision")
        if change is not None:
            return change
        if not vitems:
            vitems, valid = _preview(db, user, vtext, "ocr")
        else:
            existing = {(d.title, d.due_at) for d in db.query(DDL).filter_by(user_id=user.id).all()}
            for item in vitems:
                due = _candidate_due(item.get("due_at", ""))
                item["source"] = "ocr"
                item["duplicate"] = due is not None and (item.get("title"), due) in existing
            valid = sum(1 for item in vitems if not item.get("invalid") and not item.get("stale"))
        return {"ocr_text": vtext, "items": vitems, "count": valid, "engine": "vision",
                "message": _preview_message(vitems, valid)}

    # 路径 2：回退本地 PaddleOCR
    if not await run_in_threadpool(_ocr_engine_ready):  # import 引擎可能要几秒，别占着事件循环
        raise HTTPException(503, _OCR_UNAVAILABLE)
    fd, path = tempfile.mkstemp(suffix=ext)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        try:
            text = await run_in_threadpool(parser._run_ocr_image, path)
        except ImportError:
            raise HTTPException(503, _OCR_UNAVAILABLE)
        except Exception:  # noqa: BLE001
            logger.exception("截图 OCR 失败")
            raise HTTPException(503, "文字识别失败，请换一张更清晰的截图，或直接把通知文字粘贴到「粘贴通知提取」。")
    finally:
        try:
            os.unlink(path)                           # 临时图片不管成败都删掉
        except OSError:
            pass
    if not text.strip():
        return {"ocr_text": "", "items": [], "count": 0, "engine": "paddleocr", "message": "图片中没有识别到文字"}
    change = _exam_change_from_ocr(db, user, text, "paddleocr")
    if change is not None:
        return change
    items, valid = _preview(db, user, text, "ocr")
    return {"ocr_text": text, "items": items, "count": valid, "engine": "paddleocr",
            "message": _preview_message(items, valid)}
