"""Preview and confirm a date change for an existing exam and its study plan."""
import hashlib
import hmac
import json
import re
import unicodedata
from datetime import date, datetime, time, timedelta

from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.orm import Session

from ..models import DDL, Exam, Notification, ReviewTask
from ..security import get_jwt_secret
from .dateparse import invalid_date, parse_datetime
from .reminders import reset_reminders
from .review import MAX_HORIZON, apply_review_schedule, review_schedule_changes, review_tasks

_CHANGE = re.compile(r"(?P<direction>提前|延后|推迟|延期|延迟|顺延|挪|改期?|调整|变更)(?:至|到|为)(?!了)")
_EXAM = re.compile(r"考试|期末考|期中考")
_OLD = re.compile(r"原定(?:于)?|原计划(?:于)?|原安排(?:在)?|原考试(?:时间|日期)(?:为)?|[由从](?=\s*[\d上下本这周星期今明后])")
_BREAKS = re.compile(r"[。！？!?；;\n]+")
_OTHER_TASK = re.compile(r"作业|实验报告|上交|提交|报名")
_PENDING_CHANGE = re.compile(r"(?:考试|期末考|期中考)[^。！？；\n]{0,28}(?:改期|推迟|延期|延后|提前)(?!通知)")
_UNCLEAR_DATE = re.compile(r"改期待定|另行通知|待通知|待定|或者|或是|或改|或[上下本这周星期\d]|未确定|[?？]")
_CLOCK = re.compile(r"(?<!\d)(\d{1,2})\s*[:：]\s*(\d{1,2})(?!\d)")


class ExamChangeIn(BaseModel):
    exam_id: int = Field(gt=0)
    old_date: date
    new_date: date
    new_time: time | None = None
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class ExamChangeError(ValueError):
    def __init__(self, message: str, status_code: int = 409):
        super().__init__(message)
        self.status_code = status_code


def _needs_details(message: str) -> dict:
    return {"status": "needs_details", "message": message}


def _notice_parts(text: str) -> list[tuple[str, str, str]]:
    # OCR often wraps a sentence at the change verb. Join lines to keep the previous date.
    text = unicodedata.normalize("NFKC", text).replace("\n", " ")
    notices = []
    for sentence in _BREAKS.split(text):
        for change in _CHANGE.finditer(sentence):
            before = sentence[:change.start()]
            exams = list(_EXAM.finditer(before))
            if not exams or _OTHER_TASK.search(before[exams[-1].end():]):
                continue
            notices.append((before, sentence[change.end():], change["direction"]))
    return notices


def _eligible_exams(db: Session, user_id: int, before: str, previous: date | None,
                    target: date, today: date) -> list[Exam]:
    def compact(text: str) -> str:
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()

    exams = db.query(Exam).filter_by(user_id=user_id).all()
    text = compact(before)
    names = {compact(exam.course_name or "") for exam in exams}
    matched_names = {name for name in names if name and name in text}
    precise_names = {name for name in matched_names if not any(
        name != other and name in other for other in matched_names
    )}
    if len(precise_names) != 1:
        return []
    return [
        exam for exam in exams if compact(exam.course_name or "") in precise_names
        and (exam.exam_date.date() in {previous, target} if previous else exam.exam_date.date() >= today)
    ]


def _linked_ddl(db: Session, exam: Exam, old_day: date, new_day: date, *, lock: bool) -> DDL | None:
    start = datetime.combine(min(old_day, new_day), time.min)
    end = datetime.combine(max(old_day, new_day) + timedelta(days=1), time.min)
    query = db.query(DDL).filter(DDL.user_id == exam.user_id, DDL.due_at >= start, DDL.due_at < end)
    if lock:
        query = query.with_for_update()
    matches = []
    for ddl in query.all():
        if ddl.due_at.date() not in {old_day, new_day} or not _EXAM.search(ddl.title or ""):
            continue
        same_course = exam.course_id is not None and ddl.course_id == exam.course_id
        named_course = ddl.course_id is None and bool(exam.course_name) and exam.course_name in (ddl.title or "")
        if same_course or named_course:
            matches.append(ddl)
    if len(matches) > 1:
        raise ExamChangeError("看板上有多条可能对应的考试，请先核对原来的考试记录。")
    if matches and matches[0].status != "pending":
        raise ExamChangeError("对应的考试 DDL 已标记完成，请先核对这场考试。")
    return matches[0] if matches else None


def _revision(exam: Exam, ddl: DDL | None, tasks: list[ReviewTask], target: datetime, today: date) -> str:
    snapshot = (
        exam.user_id, exam.id, exam.exam_date.isoformat(), target.isoformat(), today.isoformat(),
        (ddl.id, ddl.due_at.isoformat()) if ddl else None,
        [(task.id, task.day.isoformat(), task.done, task.customized, task.topics) for task in tasks],
    )
    payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode()
    return hmac.new(get_jwt_secret().encode(), b"exam-change:" + payload, hashlib.sha256).hexdigest()


def _target_due(ddl: DDL | None, new_day: date, new_time: time | None, now: datetime) -> datetime:
    if not now.date() <= new_day <= now.date() + timedelta(days=MAX_HORIZON):
        raise ExamChangeError(f"请给出今天起 {MAX_HORIZON} 天内的新考试日期。", 400)
    if new_time is not None and new_time.tzinfo is not None:
        raise ExamChangeError("请填写考试地点的当地时间。", 400)
    due = datetime.combine(new_day, new_time or (ddl.due_at.time() if ddl else time(9)))
    if due < now:
        raise ExamChangeError("新的考试时间已经过去，请确认通知里的日期和时刻。", 400)
    return due


def _topic_labels(topics: list) -> list[str]:
    return [
        ("回顾 · " if item.get("review") else "") + str(item.get("point") or item.get("section") or "").strip()
        for item in topics if isinstance(item, dict) and (item.get("point") or item.get("section"))
    ]


def preview_exam_notice(db: Session, user_id: int, text: str, *, now: datetime | None = None) -> dict | None:
    notices = _notice_parts(text)
    if not notices:
        if _PENDING_CHANGE.search(text) and _UNCLEAR_DATE.search(text):
            return _needs_details("请等新考试日期明确后，再发一遍改期通知。")
        return None
    if len(notices) != 1:
        return _needs_details("这段通知里有多处考试变动，请一次发一场考试的改期通知。")

    now = now or datetime.now()
    before, after, direction = notices[0]
    # Retain question marks before sentence splitting so tentative notices need clarification.
    if (before.rstrip().endswith(("没", "没有", "不", "未"))
            or _UNCLEAR_DATE.search(text)
            or invalid_date(after, now)):
        return _needs_details("请确认课程名称和最新的考试日期。")
    hit = parse_datetime(after, now)
    clock = _CLOCK.search(after)
    if hit is None or (clock and (int(clock[1]) > 23 or int(clock[2]) > 59)):
        return _needs_details("请补充确切的新考试日期和时刻。")
    new_day = hit[0].date()
    new_time = hit[0].time() if hit[2] else None
    old_marker = _OLD.search(before)
    old_text = before[old_marker.end():] if old_marker else ""
    if old_text and invalid_date(old_text, now):
        return _needs_details("请确认通知中的原考试日期。")
    old_hit = parse_datetime(old_text, now)
    previous = old_hit[0].date() if old_hit else None
    exams = _eligible_exams(db, user_id, before, previous, new_day, now.date())
    if len(exams) != 1:
        return _needs_details("请补充课程全名和原考试日期，以便找到已有的复习计划。")

    exam = exams[0]
    old_day = exam.exam_date.date()
    try:
        ddl = _linked_ddl(db, exam, previous or old_day, new_day, lock=False)
        target = _target_due(ddl, new_day, new_time, now)
    except ExamChangeError as exc:
        return _needs_details(str(exc))
    if old_day == new_day and (new_time is None or (ddl and ddl.due_at == target)):
        return {"status": "already_applied", "message": f"「{exam.course_name}」已按这个时间安排。"}
    if previous is not None and old_day != previous:
        return _needs_details("当前计划的考试日期与通知中的原日期不同，请先核对两边的安排。")
    if (direction == "提前" and new_day > old_day
            or direction in {"延后", "推迟", "延期", "延迟", "顺延"} and new_day < old_day):
        return _needs_details("新旧日期和通知里的提前或延后方向不一致，请核对具体日期。")

    tasks = review_tasks(db, exam)
    changes = []
    if old_day != new_day:
        changes, unplaced = review_schedule_changes(tasks, new_day, now.date())
        if unplaced:
            return _needs_details("改期后有未完成的知识点排不进去，请先调整手动锁定的复习日期。")
    return {
        "status": "preview",
        "message": "请核对这场考试的时间和复习安排。",
        "course_name": exam.course_name,
        "old_due_at": ddl.due_at.isoformat() if ddl and ddl.due_at.date() == old_day else old_day.isoformat(),
        "new_due_at": target.isoformat(),
        "ddl_action": "update" if ddl else "create",
        "completed_days": [task.day.date().isoformat() for task in tasks if task.done],
        "customized_days": [task.day.date().isoformat() for task in tasks if task.customized and not task.done],
        "changes": [{
            "date": change.day.isoformat(),
            "before": _topic_labels(change.task.topics_list() if change.task else []),
            "after": _topic_labels(change.topics or []),
        } for change in sorted(changes, key=lambda change: change.day)],
        "confirmation": {
            "exam_id": exam.id, "old_date": old_day.isoformat(), "new_date": new_day.isoformat(),
            "new_time": new_time.isoformat() if new_time else None,
            "revision": _revision(exam, ddl, tasks, target, now.date()),
        },
    }


def confirm_exam_change(db: Session, user_id: int, body: ExamChangeIn,
                        *, now: datetime | None = None) -> dict:
    now = now or datetime.now()
    # A harmless update locks the exam transaction on SQLite too, where FOR UPDATE is ignored.
    locked = db.execute(update(Exam).where(Exam.id == body.exam_id, Exam.user_id == user_id)
                        .values(exam_date=Exam.exam_date))
    if locked.rowcount != 1:
        raise ExamChangeError("复习计划不存在。", 404)
    exam = db.get(Exam, body.exam_id, populate_existing=True)
    ddl = _linked_ddl(db, exam, body.old_date, body.new_date, lock=True)
    actual_day = exam.exam_date.date()
    if (actual_day == body.new_date and ddl and ddl.due_at.date() == body.new_date
            and (body.new_time is None or ddl.due_at.time() == body.new_time)):
        db.rollback()
        return {"status": "already_applied", "message": "这次改期已经确认。"}
    if actual_day != body.old_date:
        raise ExamChangeError("考试日期已更新，请重新识别通知。")

    target = _target_due(ddl, body.new_date, body.new_time, now)
    tasks = review_tasks(db, exam, lock=True)
    if not hmac.compare_digest(body.revision, _revision(exam, ddl, tasks, target, now.date())):
        raise ExamChangeError("安排已更新，请重新识别通知后再确认。")

    changes = []
    if actual_day != body.new_date:
        changes, unplaced = review_schedule_changes(tasks, body.new_date, now.date())
        if unplaced:
            raise ExamChangeError("改期后有未完成的知识点排不进去，请调整复习日期。")
        exam.exam_date = datetime.combine(body.new_date, time.min)
        if changes:
            apply_review_schedule(db, exam, changes, tasks[0].day.date())

    if ddl is None:
        ddl = DDL(user_id=user_id, course_id=exam.course_id, title=f"{exam.course_name} 考试"[:60],
                  due_at=target, detail="由考试改期通知同步", priority="high", source="review")
        db.add(ddl)
        db.flush()
    else:
        ddl.due_at = target
        reset_reminders(ddl, now)
    db.add(Notification(user_id=user_id, ddl_id=ddl.id, level="info", title=f"考试改期 · {exam.course_name}",
                        body=f"新的考试时间为 {target:%Y-%m-%d %H:%M}，请查看更新后的复习计划。"))
    db.commit()
    return {"status": "applied", "message": "考试时间和复习计划已更新。"}
