"""课程与通知路由。"""
import json
import re
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..database import get_db
from ..services.reminders import notification_copy
from ..models import Course, DDL, DocumentFile, Exam, Notification, ReviewTask, User
from ..schemas import CourseIn, CourseMergeIn, CoursePatchIn, NotificationReadIn
from ..security import get_current_user
from ..services.advisor import build_daily_briefing
from ..services.review import plan_progress

router = APIRouter(prefix="/api", tags=["misc"])

_COURSE_NAME_MAX = 40
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _course_out(db: Session, user_id: int, c: Course) -> dict:
    file_cnt = db.query(DocumentFile).filter_by(user_id=user_id, course_id=c.id).count()
    ddl_cnt = db.query(DDL).filter_by(user_id=user_id, course_id=c.id, status="pending").count()
    exam_cnt = db.query(Exam).filter_by(user_id=user_id, course_id=c.id).count()
    return {
        "id": c.id,
        "name": c.name,
        "color": c.color,
        "file_count": file_cnt,
        "ddl_count": ddl_cnt,
        "exam_count": exam_cnt,
    }


def _sync_file_course_tag(files: list[DocumentFile], course_name: str) -> None:
    for f in files:
        tags = f.tags_dict()
        tags["course"] = course_name
        f.tags = json.dumps(tags, ensure_ascii=False)


# ---------- 课程 ----------

@router.get("/courses")
def list_courses(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    courses = db.query(Course).filter_by(user_id=user.id).order_by(Course.created_at).all()
    return {"items": [_course_out(db, user.id, c) for c in courses]}


@router.post("/courses")
def create_course(body: CourseIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "课程名不能为空")
    if len(name) > _COURSE_NAME_MAX:
        raise HTTPException(400, f"课程名最多 {_COURSE_NAME_MAX} 个字符")
    if db.query(Course).filter_by(user_id=user.id, name=name).first():
        raise HTTPException(409, "课程已存在")
    course = Course(user_id=user.id, name=name,
                    color=body.color if _COLOR_RE.match(body.color or "") else "#7B4B9A")
    db.add(course)
    db.commit()
    return _course_out(db, user.id, course)


@router.patch("/courses/{course_id}")
def update_course(course_id: int, body: CoursePatchIn, user: User = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    course = db.get(Course, course_id)
    if course is None or course.user_id != user.id:
        raise HTTPException(404, "课程不存在")
    sent = body.model_dump(exclude_unset=True)
    if "name" in sent and sent["name"] is not None:
        name = sent["name"].strip()
        if not name:
            raise HTTPException(400, "课程名不能为空")
        if len(name) > _COURSE_NAME_MAX:
            raise HTTPException(400, f"课程名最多 {_COURSE_NAME_MAX} 个字符")
        dup = db.query(Course).filter_by(user_id=user.id, name=name).first()
        if dup is not None and dup.id != course.id:
            raise HTTPException(409, "已有同名课程，可直接合并")
        if name != course.name:
            course.name = name
            # 同步更新关联资料的标签与复习计划上的课程名
            _sync_file_course_tag(
                db.query(DocumentFile).filter_by(user_id=user.id, course_id=course.id).all(),
                name,
            )
            db.query(Exam).filter_by(user_id=user.id, course_id=course.id) \
                .update({"course_name": name}, synchronize_session=False)
    if "color" in sent and sent["color"]:
        if not _COLOR_RE.match(sent["color"]):
            raise HTTPException(400, "颜色格式应为 #RRGGBB")
        course.color = sent["color"]
    db.commit()
    return _course_out(db, user.id, course)


@router.post("/courses/{course_id}/merge")
def merge_course(course_id: int, body: CourseMergeIn, user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    """把一门课程（通常是重复/别名课程）的资料、DDL、复习计划合并到目标课程，然后删除源课程。"""
    source = db.get(Course, course_id)
    target = db.get(Course, body.target_course_id)
    if source is None or source.user_id != user.id:
        raise HTTPException(404, "源课程不存在")
    if target is None or target.user_id != user.id:
        raise HTTPException(404, "目标课程不存在")
    if source.id == target.id:
        raise HTTPException(400, "不能合并到同一门课程")

    src_files = db.query(DocumentFile).filter_by(user_id=user.id, course_id=source.id).all()
    for f in src_files:
        f.course_id = target.id
    _sync_file_course_tag(src_files, target.name)
    db.flush()

    db.query(DDL).filter_by(user_id=user.id, course_id=source.id) \
        .update({"course_id": target.id}, synchronize_session=False)

    # 若目标课程已有同日复习计划，避免重复；其余复习计划归入目标课程
    target_exam_days = {
        e.exam_date.date() for e in db.query(Exam).filter_by(user_id=user.id, course_id=target.id).all()
        if e.exam_date is not None
    }
    for e in db.query(Exam).filter_by(user_id=user.id, course_id=source.id).all():
        if e.exam_date is not None and e.exam_date.date() in target_exam_days:
            db.query(ReviewTask).filter_by(exam_id=e.id).delete(synchronize_session=False)
            db.delete(e)
        else:
            e.course_id = target.id
            e.course_name = target.name
    db.flush()

    db.delete(source)
    db.commit()
    return {"ok": True, "target": _course_out(db, user.id, target)}


@router.delete("/courses/{course_id}")
def delete_course(course_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    course = db.get(Course, course_id)
    if course is None or course.user_id != user.id:
        raise HTTPException(404, "课程不存在")
    # 删课程不删资料和任务：它们只是变成「未分类」，并同步清掉文件 tags 里的旧课程名
    course_files = db.query(DocumentFile).filter_by(user_id=user.id, course_id=course.id).all()
    for f in course_files:
        f.course_id = None
    _sync_file_course_tag(course_files, "")
    db.flush()
    for model in (DDL, Exam):
        db.query(model).filter_by(user_id=user.id, course_id=course.id) \
            .update({"course_id": None}, synchronize_session=False)
    db.delete(course)
    db.commit()
    return {"ok": True}


# ---------- 通知（DDL 主动提醒） ----------
@router.get("/notifications")
def list_notifications(only_unread: bool = False, user: User = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    q = db.query(Notification).filter_by(user_id=user.id)
    if only_unread:
        q = q.filter_by(read=False)
    items = q.order_by(Notification.id.desc()).limit(50).all()
    dicts = []
    for n in items:
        title, body = notification_copy(n)
        dicts.append({
            "id": n.id, "level": n.level, "title": title, "body": body, "read": n.read,
            "ddl_id": n.ddl_id, "created_at": n.created_at.isoformat() if n.created_at else "",
        })
    return {"items": dicts, "unread": sum(1 for i in dicts if not i["read"])}


@router.post("/notifications/read")
def mark_read(body: NotificationReadIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if body.all:
        db.query(Notification).filter_by(user_id=user.id, read=False) \
            .update({"read": True}, synchronize_session=False)
    elif body.id is not None:
        # 只能标记自己的通知：别人的通知 id 当作不存在，静默忽略
        n = db.get(Notification, body.id)
        if n is not None and n.user_id == user.id:
            n.read = True
    db.commit()
    return {"ok": True}


# ---------- 仪表盘快捷卡片 ----------

def _as_date(value) -> date | None:
    """DDL.due_at / Exam.exam_date / ReviewTask.day 理论上都是 datetime；遇到别的类型（老数据、空值）就当没有。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return None


def _points(task: ReviewTask) -> list[str]:
    """当日知识点名称。topics 是 JSON 文本，内容不保证是规范的列表，逐项判断。"""
    items = task.topics_list()
    if not isinstance(items, list):
        return []
    return [p.get("point", "") for p in items if isinstance(p, dict)]


def dashboard_data(db: Session, user_id: int, now: datetime) -> dict:
    """仪表盘的全部卡片。空账号、字段缺失或脏数据都只会得到空卡片，不会报错。"""
    today = now.date()
    week_end = today + timedelta(days=7)
    pending = db.query(DDL).filter(DDL.user_id == user_id, DDL.status == "pending").order_by(DDL.due_at).all()
    today_ddl, overdue_ddl, week_count, overdue_count = [], [], 0, 0
    for d in pending:
        due = _as_date(d.due_at)
        if due is None:
            continue
        is_overdue = d.due_at < now
        if is_overdue:
            overdue_count += 1
        course_name = d.course.name if d.course else ""
        if due < today:
            overdue_ddl.append({
                "id": d.id, "title": d.title,
                "due_at": d.due_at.strftime("%m-%d %H:%M"),
                "priority": d.priority, "course": course_name,
                "days_overdue": (today - due).days, "overdue": True,
            })
        elif due == today:
            today_ddl.append({
                "id": d.id, "title": d.title,
                "due_at": d.due_at.strftime("%H:%M"),
                "priority": d.priority, "course": course_name,
                "overdue": is_overdue,
            })
        elif today < due <= week_end:
            week_count += 1

    upcoming = [(e, _as_date(e.exam_date)) for e in db.query(Exam).filter_by(user_id=user_id).all()]
    exams = sorted(((e, day) for e, day in upcoming if day is not None and day >= today),
                   key=lambda pair: pair[1])[:2]          # 最近的两场考试
    review_summary = []
    for e, exam_day in exams:
        tasks = db.query(ReviewTask).filter_by(exam_id=e.id).all()
        prog = plan_progress(e, tasks)
        if prog["total_points"]:
            pct = prog["percent"]
        else:
            total = sum(len(_points(t)) for t in tasks)
            done = sum(len(_points(t)) for t in tasks if t.done)
            pct = round(done * 100 / total, 1) if total else 0
        today_task = next((t for t in sorted(tasks, key=lambda x: x.order_index)
                           if _as_date(t.day) == today), None)
        review_summary.append({
            "exam_id": e.id, "course_id": e.course_id, "course_name": e.course_name,
            "exam_date": e.exam_date.strftime("%m-%d"),
            "days_to_exam": (exam_day - today).days,
            "percent": pct,
            "today_topics": _points(today_task)[:5] if today_task else [],
        })

    recent_files = db.query(DocumentFile).filter_by(user_id=user_id) \
        .order_by(DocumentFile.created_at.desc()).limit(3).all()
    return {
        "today_ddl": today_ddl,
        "overdue_ddl": overdue_ddl,
        "overdue_count": overdue_count,
        "week_ddl_count": week_count,
        "files_count": db.query(DocumentFile).filter_by(user_id=user_id).count(),
        "reviews": review_summary,
        "recent_files": [{"id": f.id, "filename": f.filename,
                           "course_id": f.course_id,
                           "course": f.course.name if f.course else "未分类"} for f in recent_files],
        "briefing": build_daily_briefing(db, user_id, now),
    }


@router.get("/dashboard")
def dashboard(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return dashboard_data(db, user.id, datetime.now())


@router.get("/dashboard/briefing")
def dashboard_briefing(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """今日学业简报与 DDL 过载冲突预警。"""
    return build_daily_briefing(db, user.id, datetime.now())
