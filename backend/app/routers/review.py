"""复习计划路由。"""
import hashlib
import json
import re
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import update
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Course, DDL, Exam, Notification, ReviewTask, User
from ..security import get_current_user
from ..services.reminders import reset_reminders
from ..services.review import (DEFAULT_HOURS, MAX_HORIZON, create_plan, is_learn, plan_progress,
                               reschedule_after_progress, selectable_points, sync_exam_ddl, today)

router = APIRouter(prefix="/api/review", tags=["review"])

_WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
_DATE_RE = re.compile(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ].*)?$")


class PlanIn(BaseModel):
    course_id: int
    course_name: str = ""
    exam_date: str                             # YYYY-MM-DD，可以带时间部分（只取日期）
    hours_per_day: float = DEFAULT_HOURS       # 每天能投入的小时数；超出 0.5~8 会收敛到边界，不报错
    replace: bool = False                      # 这门课已有计划时：true 替换重建，false 返回 409
    sync_exam_ddl: bool = True                 # 是否同步在 DDL 看板挂一条考试日程（已有同一天考试不重复）


class TaskDoneIn(BaseModel):
    done: bool | None = None                   # 不传就切换完成状态（兼容早期不带参数的调用）


class ExistingTopicIn(BaseModel):
    kind: Literal["existing"]
    index: int = Field(ge=0)


class KnowledgeTopicIn(BaseModel):
    kind: Literal["knowledge"]
    index: int = Field(ge=0)


class CustomTopicIn(BaseModel):
    kind: Literal["custom"]
    point: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class TaskTopicsIn(BaseModel):
    revision: str = Field(min_length=64, max_length=64)
    items: list[Annotated[ExistingTopicIn | KnowledgeTopicIn | CustomTopicIn, Field(discriminator="kind")]] = Field(max_length=256)


class PlanPatchIn(BaseModel):
    """调整考试日期或每日复习时长，保留所有已打卡进度并自动重排剩余知识点。"""

    exam_date: str | None = None
    hours_per_day: float | None = None
    sync_exam_ddl: bool = True


def _parse_exam_date(text: str) -> datetime:
    """只认 YYYY-MM-DD（可带时间部分）；格式不对或日历上不存在的日期一律 400，不回显原始输入。"""
    m = _DATE_RE.match(text or "")
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    raise HTTPException(400, "考试日期格式应为 YYYY-MM-DD")


def _load(topics: list) -> int:
    """当天的任务量：要学的知识点数 + 回顾数（不含「考前回顾 / 预热 / 缓冲」这类提示项）。"""
    return sum(1 for it in topics if it.get("review") or is_learn(it))


def _topic_revision(task: ReviewTask) -> str:
    return hashlib.sha256(f"{task.done}:{task.topics}".encode()).hexdigest()


def _day_out(t: ReviewTask, today_: datetime) -> dict:
    topics = [it for it in t.topics_list() if isinstance(it, dict)]
    return {
        "task_id": t.id, "date": t.day.strftime("%Y-%m-%d"),
        "weekday": _WEEKDAYS[t.day.weekday()],
        "topics": topics, "done": t.done, "is_today": t.day.date() == today_.date(),
        "load": _load(topics), "customized": t.customized, "revision": _topic_revision(t),
    }


def _exam_out(db: Session, exam: Exam) -> dict:
    now = datetime.now()
    tasks = db.query(ReviewTask).filter_by(exam_id=exam.id).order_by(ReviewTask.day, ReviewTask.id).all()
    return {
        "exam_id": exam.id, "course_id": exam.course_id, "course_name": exam.course_name,
        "exam_date": exam.exam_date.strftime("%Y-%m-%d"), "progress": plan_progress(exam, tasks),
        "knowledge_tree": exam.tree(), "topic_options": selectable_points(exam.tree()),
        "days": [_day_out(t, now) for t in tasks],
    }


@router.get("")
def list_exams(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    now = datetime.combine(today(), datetime.min.time())
    exams = db.query(Exam).filter_by(user_id=user.id).order_by(Exam.exam_date, Exam.id).all()
    return {"items": [_exam_out(db, e) for e in exams]}


@router.post("/plan", status_code=201)
async def make_plan(body: PlanIn, response: Response, user: User = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    exam_day = _parse_exam_date(body.exam_date).date()
    if exam_day < today():
        raise HTTPException(400, "考试日期已经过去")          # 今天考是允许的：生成「今天学完 + 考前回顾」的计划
    if (exam_day - today()).days > MAX_HORIZON:
        raise HTTPException(400, f"考试日期太远了，请确认一下（最多支持 {MAX_HORIZON} 天内）")
    course = db.get(Course, body.course_id)
    if course is None or course.user_id != user.id:
        raise HTTPException(404, "课程不存在，请先上传该课程资料")
    replaced = body.replace and db.query(Exam).filter_by(user_id=user.id, course_id=course.id).count() > 0
    try:
        exam = await create_plan(db, user.id, course.id, course.name or body.course_name[:100], exam_day,
                                 body.hours_per_day, replace=body.replace, sync_ddl=body.sync_exam_ddl)
    except ValueError as exc:
        if str(exc) == "already exists":
            raise HTTPException(409, "这门课已经有复习计划了，重新生成会替换原有计划") from exc
        raise
    response.status_code = 200 if replaced else 201       # 替换原有计划算更新，返回 200
    return _exam_out(db, exam)


@router.get("/today")
def today_tasks(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """今天的复习任务（本地时间），跨所有计划。"""
    start = datetime.combine(today(), datetime.min.time())
    tasks = db.query(ReviewTask).filter(
        ReviewTask.user_id == user.id, ReviewTask.day >= start, ReviewTask.day < start + timedelta(days=1),
    ).order_by(ReviewTask.day, ReviewTask.id).all()
    items = []
    for t in tasks:
        exam = t.exam
        items.append({
            "task_id": t.id, "exam_id": t.exam_id,
            "course_name": exam.course_name if exam else "", "exam_date": exam.exam_date.strftime("%Y-%m-%d") if exam else "",
            "date": t.day.strftime("%Y-%m-%d"), "topics": [it for it in t.topics_list() if isinstance(it, dict)],
            "done": t.done, "load": _load([it for it in t.topics_list() if isinstance(it, dict)]),
        })
    return {"items": items}


@router.patch("/tasks/{task_id}")
def toggle_task(task_id: int, body: TaskDoneIn, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    task = db.get(ReviewTask, task_id)
    if task is None or task.user_id != user.id:
        raise HTTPException(404, "任务不存在")
    exam = db.get(Exam, task.exam_id)
    if exam is None:
        raise HTTPException(404, "计划不存在")
    task.done = not task.done if body.done is None else body.done
    db.commit()
    reschedule_after_progress(db, exam)     # 打勾和取消都重排：后面的安排跟着实际进度走
    return _exam_out(db, exam)


@router.put("/tasks/{task_id}/topics")
def edit_task_topics(task_id: int, body: TaskTopicsIn, user: User = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    task = db.get(ReviewTask, task_id)
    if task is None or task.user_id != user.id or task.exam is None or task.exam.user_id != user.id:
        raise HTTPException(404, "任务不存在")
    if body.revision != _topic_revision(task):
        raise HTTPException(409, "当天任务已更新，请重新打开编辑")

    existing = [item for item in task.topics_list() if isinstance(item, dict)]
    options = selectable_points(task.exam.tree())
    topics = []
    for item in body.items:
        if isinstance(item, CustomTopicIn):
            topics.append({"chapter": "自定义", "point": item.point, "custom": True})
            continue
        source = existing if isinstance(item, ExistingTopicIn) else options
        if item.index >= len(source):
            raise HTTPException(400, "选中的任务已不可用，请重新打开编辑")
        topic = source[item.index]
        if not isinstance(item, KnowledgeTopicIn) or topic not in topics:
            topics.append(topic)
    if topics == existing:
        return _exam_out(db, task.exam)

    result = db.execute(update(ReviewTask).where(
        ReviewTask.id == task_id, ReviewTask.user_id == user.id,
        ReviewTask.topics == task.topics, ReviewTask.done == task.done,
    ).values(topics=json.dumps(topics, ensure_ascii=False), customized=True, done=False))
    if result.rowcount != 1:
        raise HTTPException(409, "当天任务已更新，请重新打开编辑")
    db.commit()
    return _exam_out(db, task.exam)


@router.patch("/{exam_id}")
def update_plan(exam_id: int, body: PlanPatchIn, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """修改考试日期或每日复习时长：保留已完成进度，只重排剩余知识点，并同步更新关联考试 DDL。"""
    exam = db.get(Exam, exam_id)
    if exam is None or exam.user_id != user.id:
        raise HTTPException(404, "计划不存在")
    old_day = exam.exam_date.date() if exam.exam_date else None
    new_day = old_day
    if body.exam_date is not None:
        parsed_day = _parse_exam_date(body.exam_date).date()
        if parsed_day < today():
            raise HTTPException(400, "考试日期已经过去")
        if (parsed_day - today()).days > MAX_HORIZON:
            raise HTTPException(400, f"考试日期太远了，请确认一下（最多支持 {MAX_HORIZON} 天内）")
        exam.exam_date = datetime(parsed_day.year, parsed_day.month, parsed_day.day)
        new_day = parsed_day
    db.commit()

    # 若之前由复习计划自动挂过考试 DDL，同步移动其日期
    if body.sync_exam_ddl and new_day is not None and old_day is not None and new_day != old_day:
        old_start = datetime(old_day.year, old_day.month, old_day.day)
        old_end = old_start + timedelta(days=1)
        synced = (
            db.query(DDL)
            .filter(
                DDL.user_id == user.id,
                DDL.source == "review",
                DDL.course_id == exam.course_id,
                DDL.due_at >= old_start,
                DDL.due_at < old_end,
            )
            .first()
        )
        if synced is not None:
            new_due = datetime(new_day.year, new_day.month, new_day.day, synced.due_at.hour, synced.due_at.minute)
            if new_due < datetime.now():
                new_due = datetime(new_day.year, new_day.month, new_day.day, 23, 59)
            synced.due_at = new_due
            reset_reminders(synced)
            db.commit()
        else:
            sync_exam_ddl(db, user.id, exam.course_id, exam.course_name, new_day)

    reschedule_after_progress(db, exam, hours_per_day=body.hours_per_day)
    return _exam_out(db, exam)


@router.delete("/{exam_id}")
def delete_plan(exam_id: int, delete_exam_ddl: bool = False, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    exam = db.get(Exam, exam_id)
    if exam is None or exam.user_id != user.id:
        raise HTTPException(404, "计划不存在")
    if delete_exam_ddl and exam.exam_date is not None:
        day = exam.exam_date.date()
        start = datetime(day.year, day.month, day.day)
        end = start + timedelta(days=1)
        synced_ddls = (
            db.query(DDL)
            .filter(
                DDL.user_id == user.id,
                DDL.source == "review",
                DDL.course_id == exam.course_id,
                DDL.due_at >= start,
                DDL.due_at < end,
            )
            .all()
        )
        for d in synced_ddls:
            db.query(Notification).filter(Notification.user_id == user.id, Notification.ddl_id == d.id) \
                .delete(synchronize_session=False)
            db.delete(d)
    db.query(ReviewTask).filter_by(exam_id=exam.id).delete()
    db.delete(exam)
    db.commit()
    return {"ok": True}
