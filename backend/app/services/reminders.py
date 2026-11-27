"""主动提醒服务：截止前 7天/3天/1天/1小时 分档推送站内通知（可选邮件），另有过期提醒与每日复习提醒。"""
import asyncio
import json
import logging
import re
import smtplib
from datetime import datetime, timedelta
from email.mime.text import MIMEText

from sqlalchemy.orm import Session

from ..config import settings
from ..models import DDL, DocumentFile, Exam, Notification, ReviewTask, User
from .advisor import related_files_for_ddl
from .webhook import send_webhook

logger = logging.getLogger("zhinan.reminder")

# 档位由远到近；窗口一层套一层，所以近的档位到期时，比它远的档位必然也都到了
STAGES = [
    ("7d", timedelta(days=7), "warning"),
    ("3d", timedelta(days=3), "warning"),
    ("1d", timedelta(days=1), "urgent"),
    ("1h", timedelta(hours=1), "urgent"),
]
OVERDUE = "overdue"
# 过期太久的任务再弹「已过期」只剩打扰（比如服务停了半个月后重启）：只提醒这段时间内过期的
OVERDUE_WINDOW = timedelta(days=3)
# 每日复习提醒：当天 08:00 之后的第一次扫描
REVIEW_HOUR = 8
REVIEW_TITLE_PREFIX = "今日复习："

# 在线程里发邮件的任务留个引用，免得还没发完就被回收
_mail_tasks: set = set()


def _fmt(dt: datetime) -> str:
    return dt.strftime("%m月%d日 %H:%M")


def _sent_keys(ddl: DDL) -> list[str]:
    """已经提醒过的档位，按 STAGES 的顺序。库里的旧数据可能不是列表，坏数据一律当作没提醒过。"""
    try:
        data = json.loads(ddl.reminded or "[]")
    except (TypeError, ValueError):
        return []
    keys = {k for k in data if isinstance(k, str)} if isinstance(data, list) else set()
    return [s[0] for s in STAGES if s[0] in keys] + ([OVERDUE] if OVERDUE in keys else [])


def _time_left(left: timedelta) -> str:
    if left.days >= 1:
        return f"{left.days}天后"
    hours = int(left.total_seconds() // 3600)
    return f"{hours}小时后" if hours else "不到1小时"


def notification_copy(n: Notification) -> tuple[str, str]:
    """兼容已经生成的通知，只替换系统写入的剩余时间。"""
    if n.ddl_id is None or not n.title.startswith("⏰ "):
        return n.title, n.body
    old, separator, title = n.title.removeprefix("⏰ ").partition("截止：")
    match = re.fullmatch(r"(\d+)小时后", old)
    if not separator or (old not in ("一周后", "明天") and not (match and int(match[1]) >= 24)):
        return n.title, n.body
    if match:
        human = f"{int(match[1]) // 24}天后"
    elif old == "明天":
        # 旧版「明天」可能只剩几小时，从通知记录的截止时刻和发送时间计算。
        due = re.search(r" 将于 (\d{2})月(\d{2})日 (\d{2}):(\d{2}) 截止（明天）", n.body)
        if not due or not n.created_at:
            return n.title, n.body
        month, day, hour, minute = map(int, due.groups())
        year = n.created_at.year + (month < n.created_at.month)
        try:
            left = datetime(year, month, day, hour, minute) - n.created_at
        except ValueError:
            return n.title, n.body
        human = _time_left(left)
    else:
        human = "7天后"
    return f"⏰ {human}截止：{title}", n.body.replace(f"截止（{old}）", f"截止（{human}）", 1)


def _due_event(ddl: DDL, now: datetime) -> dict | None:
    """这条任务这一次扫描要不要提醒、提醒什么。只做计算，不碰数据库。

    一次扫描只发最紧急的那个到期档位；比它远的档位（窗口更大，必然也到期了）悄悄记为已发。
    否则任务建得晚、或者服务停过一阵之后，会在连续几次扫描里把 一周/3天/明天 接着各喊一遍。
    """
    sent = _sent_keys(ddl)
    left = ddl.due_at - now
    if left <= timedelta(0):
        if OVERDUE in sent:
            return None
        return {"reminded": [s[0] for s in STAGES] + [OVERDUE], "level": "urgent",
                "title": f"已过期：{ddl.title}",
                "body": f"{ddl.title} 已于 {_fmt(ddl.due_at)} 截止，还没有标记完成。已经交了的话，记得标记为完成。"}
    reached = [s[0] for s in STAGES if left <= s[1]]
    todo = [key for key in reached if key not in sent]
    if not todo:
        return None
    key = todo[-1]                                               # 最紧急的未发送档位
    human = _time_left(left)
    return {"reminded": [s[0] for s in STAGES if s[0] in sent or s[0] in reached] + ([OVERDUE] if OVERDUE in sent else []),
            "level": next(s[2] for s in STAGES if s[0] == key),
            "title": f"⏰ {human}截止：{ddl.title}",
            "body": f"{ddl.title} 将于 {_fmt(ddl.due_at)} 截止（{human}），请尽快完成。"}


def reset_reminders(ddl: DDL, now: datetime | None = None) -> list[str]:
    """截止时间改过之后，重新核对「已发送」的档位；返回保留下来的档位。只改对象，由调用方提交。

    推后之后已经不在某个档位的时间窗口里了（due - now > window）：这个档位当作没发过，
    等真正到了再提醒一次；还在窗口里的保持已发送，不会重复打扰。
    过期（overdue）同理：现在没过期就清掉，以后再过期还能提醒一次。
    """
    now = now or datetime.now()
    left = ddl.due_at - now
    sent = _sent_keys(ddl)
    kept = [s[0] for s in STAGES if s[0] in sent and left <= s[1]]
    if OVERDUE in sent and left <= timedelta(0):
        kept.append(OVERDUE)
    ddl.reminded = json.dumps(kept)
    return kept


def _muted(user: User) -> bool:
    """用户在设置里关掉了「DDL 提醒」：站内通知和邮件都不发。"""
    return user.settings_dict().get("notify_ddl", True) is False


def _muted_review(user: User) -> bool:
    """每日复习提醒开关：若显式设置了 notify_review 则以它为准，否则兼容跟随 notify_ddl。"""
    s = user.settings_dict()
    if "notify_review" in s and isinstance(s["notify_review"], bool):
        return s["notify_review"] is False
    return s.get("notify_ddl", True) is False


def _remind_reviews(db: Session, now: datetime, users: dict, webhooks: list[tuple[str, str, str]]) -> int:
    """每天 08:00 后的第一次扫描：今天有没完成的复习任务就提醒一次，每人每天最多一条。"""
    if now.hour < REVIEW_HOUR:
        return 0
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    tasks = db.query(ReviewTask).filter(
        ReviewTask.done.is_(False), ReviewTask.day >= today, ReviewTask.day < today + timedelta(days=1)).all()
    by_user: dict[int, list[ReviewTask]] = {}
    for t in tasks:
        by_user.setdefault(t.user_id, []).append(t)
    count = 0
    for uid, items in by_user.items():
        user = users.get(uid)
        if user is None or _muted_review(user):
            continue
        reminded = db.query(Notification.id).filter(
            Notification.user_id == uid, Notification.created_at >= today,
            Notification.title.like(REVIEW_TITLE_PREFIX + "%")).first()
        if reminded:
            continue
        exam_ids = {t.exam_id for t in items}
        exams = {e.id: e for e in db.query(Exam).filter(Exam.user_id == uid, Exam.id.in_(exam_ids)).all()}
        points: dict[int, int] = {}                              # 考试 → 今天要复习的知识点数
        for t in items:
            if t.exam_id in exams:
                points[t.exam_id] = points.get(t.exam_id, 0) + len(t.topics_list())
        if not points:
            continue
        names = [exams[eid].course_name or "复习" for eid in points]
        total = sum(points.values())
        title = f"{REVIEW_TITLE_PREFIX}{'、'.join(names[:3])}{'等' if len(names) > 3 else ''} · {total} 个知识点"
        lines = [f"· {exams[eid].course_name or '复习'}：{n} 个知识点" for eid, n in points.items()]
        body = f"今天的复习安排（共 {total} 个知识点）：\n" + "\n".join(lines) + "\n完成后到「复习计划」里打勾。"
        # created_at 用扫描时刻：上面判断「今天发过没有」比的也是这个时刻
        db.add(Notification(user_id=uid, ddl_id=None, level="info", title=title, created_at=now, body=body))
        wh = (user.settings_dict().get("webhook_url") or "").strip()
        if wh:
            webhooks.append((wh, title, body))
        count += 1
    return count


def scan_and_notify(db: Session, now: datetime | None = None) -> int:
    """扫描一遍：DDL 分档提醒、过期提醒、每日复习提醒。返回新建的站内通知条数。"""
    now = now or datetime.now()
    users = {u.id: u for u in db.query(User).all()}
    files_by_user: dict[int, list[DocumentFile]] = {}
    for doc in db.query(DocumentFile).all():
        files_by_user.setdefault(doc.user_id, []).append(doc)
    created, changed = 0, 0
    mails: list[tuple[str, str, str]] = []
    webhooks: list[tuple[str, str, str]] = []
    ddls = db.query(DDL).filter(DDL.status == "pending", DDL.due_at > now - OVERDUE_WINDOW).all()
    for ddl in ddls:
        user = users.get(ddl.user_id)
        if user is None:
            continue
        event = _due_event(ddl, now)
        if event is None:
            continue
        changed += 1
        # 关了提醒的用户也照样记档位：不然重新打开后会一下补发好几个过时的提醒
        ddl.reminded = json.dumps(event["reminded"])
        if _muted(user):
            continue
        body = event["body"]
        # 兑现「提醒到了也能直达对应课件」：附上最相关的 1–2 份资料名
        rel = related_files_for_ddl(db, user.id, ddl, files=files_by_user.get(user.id, []), limit=2)
        if rel:
            rel_names = "、".join(f"《{f['filename']}》" for f in rel)
            body = f"{body}\n相关资料：{rel_names}"
        created += 1
        db.add(Notification(user_id=user.id, ddl_id=ddl.id, level=event["level"], created_at=now,
                            title=event["title"], body=body))
        if settings.email_enabled and user.email:
            mails.append((user.email, event["title"], body))
        wh = (user.settings_dict().get("webhook_url") or "").strip()
        if wh:
            webhooks.append((wh, event["title"], body))
    created += _remind_reviews(db, now, users, webhooks)
    if created or changed:
        try:
            db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("提醒扫描写库失败，这一轮放弃")
            return 0
    for mail in mails:
        _schedule_mail(*mail)
    for wh in webhooks:
        _schedule_webhook(*wh)
    return created


def _schedule_webhook(url: str, title: str, body: str) -> None:
    """在事件循环中异步推送 Webhook，不阻塞定时扫描。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(send_webhook(url, title, body))
    _mail_tasks.add(task)
    task.add_done_callback(_mail_tasks.discard)


# ---------------- 邮件 ----------------

def _send_mail(to: str, subject: str, body: str) -> None:
    msg = MIMEText(f"【{settings.app_name}】{body}", "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = settings.smtp_user
    msg["To"] = to
    with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=10) as s:
        s.login(settings.smtp_user, settings.smtp_password)
        s.sendmail(settings.smtp_user, [to], msg.as_string())


async def _send_mail_in_thread(to: str, subject: str, body: str) -> None:
    try:
        await asyncio.to_thread(_send_mail, to, subject, body)    # SMTP 可能要等十几秒，不能占着事件循环
    except Exception as exc:  # noqa: BLE001
        logger.warning("邮件提醒发送失败: %s", exc)


def _schedule_mail(to: str, subject: str, body: str) -> None:
    """有事件循环（后台扫描）时把发邮件丢进线程；没有事件循环（脚本里直接调用）时就地发。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        try:
            _send_mail(to, subject, body)
        except Exception as exc:  # noqa: BLE001
            logger.warning("邮件提醒发送失败: %s", exc)
        return
    task = loop.create_task(_send_mail_in_thread(to, subject, body))
    _mail_tasks.add(task)
    task.add_done_callback(_mail_tasks.discard)


async def reminder_loop(session_factory, interval_sec: int = 60) -> None:
    """后台循环：启动 10 秒后做第一次扫描，之后每 interval_sec 秒一次。"""
    logger.info("主动提醒服务已启动（每 %d 秒扫描一次）", interval_sec)
    await asyncio.sleep(10)          # 先让建表、种子数据、模型加载跑完
    while True:
        try:
            db = session_factory()
            try:
                scan_and_notify(db)
            finally:
                db.close()
        except Exception:  # noqa: BLE001
            logger.exception("提醒扫描异常")
        await asyncio.sleep(interval_sec)
