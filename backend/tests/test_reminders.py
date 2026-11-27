"""主动提醒服务的单元测试：分档只发一次、说法属实、过期只提醒一次、尊重开关、每日复习、改期后重置。

运行：cd backend && python -m pytest tests -q
"""
import asyncio
import json
import smtplib
import threading
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.database import SessionLocal, init_db
from app.models import DDL, Exam, Notification, ReviewTask, User
from app.services import reminders

# 基准时间：2026-12-01 是星期二
NOW = datetime(2026, 12, 1, 10, 0, 0)


@pytest.fixture()
def db():
    init_db()
    session = SessionLocal()
    yield session
    session.rollback()
    session.close()


def make_user(db, **settings) -> User:
    user = User(username=f"rem-{uuid.uuid4().hex[:10]}", password_hash="x",
                settings=json.dumps(settings, ensure_ascii=False))
    db.add(user)
    db.commit()
    return user


def make_ddl(db, user, due, title="数据结构作业") -> DDL:
    ddl = DDL(user_id=user.id, title=title, due_at=due)
    db.add(ddl)
    db.commit()
    return ddl


def notifications(db, user) -> list[Notification]:
    return db.query(Notification).filter_by(user_id=user.id).order_by(Notification.id).all()


def titles(db, user) -> list[str]:
    return [n.title for n in notifications(db, user)]


def scan(db, user, now=NOW) -> int:
    """扫描一次，返回这位用户新收到的通知数（扫描是全局的，只看这位用户的）。"""
    before = len(notifications(db, user))
    reminders.scan_and_notify(db, now=now)
    db.expire_all()
    return len(notifications(db, user)) - before


# ---------------- 分档提醒 ----------------

def test_ddl_due_in_two_hours_sends_exactly_one_truthful_notification(db):
    user = make_user(db)
    ddl = make_ddl(db, user, NOW + timedelta(hours=2))
    ddl_id = ddl.id

    assert scan(db, user) == 1
    notes = notifications(db, user)
    assert len(notes) == 1
    assert notes[0].title == "⏰ 2小时后截止：数据结构作业"       # 不是「1小时后」，也不是「明天」
    assert notes[0].ddl_id == ddl_id and notes[0].level == "urgent"
    # 7天/3天/1天 三个档位同时到期：只发最紧急的一个，其余悄悄记为已发
    assert db.get(DDL, ddl_id).reminded_list() == ["7d", "3d", "1d"]

    assert scan(db, user, NOW + timedelta(minutes=1)) == 0          # 下一次扫描不再喊
    assert len(notifications(db, user)) == 1

    assert scan(db, user, NOW + timedelta(minutes=61)) == 1         # 进入最后 1 小时：只发这一个档位
    assert titles(db, user) == ["⏰ 2小时后截止：数据结构作业", "⏰ 不到1小时截止：数据结构作业"]
    assert db.get(DDL, ddl_id).reminded_list() == ["7d", "3d", "1d", "1h"]
    assert scan(db, user, NOW + timedelta(minutes=62)) == 0


def test_stage_progression_7d_3d_1d_1h(db):
    user = make_user(db)
    ddl = make_ddl(db, user, NOW + timedelta(days=8))

    assert scan(db, user) == 0                                    # 还没进任何档位
    assert scan(db, user, NOW + timedelta(days=1)) == 1           # 还剩 7 天
    assert scan(db, user, NOW + timedelta(days=2)) == 0
    assert scan(db, user, NOW + timedelta(days=5)) == 1           # 还剩 3 天
    assert scan(db, user, NOW + timedelta(days=7)) == 1           # 还剩 1 天
    assert scan(db, user, NOW + timedelta(days=7, hours=23)) == 1  # 还剩 1 小时
    assert scan(db, user, NOW + timedelta(days=7, hours=23, minutes=5)) == 0

    assert titles(db, user) == ["⏰ 7天后截止：数据结构作业", "⏰ 3天后截止：数据结构作业",
                                "⏰ 1天后截止：数据结构作业", "⏰ 1小时后截止：数据结构作业"]
    assert db.get(DDL, ddl.id).reminded_list() == ["7d", "3d", "1d", "1h"]
    assert [n.level for n in notifications(db, user)] == ["warning", "warning", "urgent", "urgent"]


@pytest.mark.parametrize("left, expect, forbidden", [
    (timedelta(days=5), "5天后截止", ("120小时后截止",)),
    (timedelta(days=1), "1天后截止", ("24小时后截止",)),
    (timedelta(minutes=30), "不到1小时截止", ("1小时后截止",)),
    (timedelta(days=2), "2天后截止", ("3天后截止", "明天截止")),
    (timedelta(days=2, hours=12), "2天后截止", ("3天后截止",)),     # 隔 2 天：不能说「3天后」
    (timedelta(hours=10), "10小时后截止", ("明天截止",)),             # 当天晚上：不能说「明天」
    (timedelta(hours=1, minutes=20), "1小时后截止", ("明天截止",)),
])
def test_labels_tell_the_real_remaining_time(db, left, expect, forbidden):
    user = make_user(db)
    make_ddl(db, user, NOW + left, title="实验报告")
    assert scan(db, user) == 1
    got = titles(db, user)
    assert got == [f"⏰ {expect}：实验报告"], got
    for word in forbidden:
        assert word not in got[0]


def test_due_tomorrow_in_less_than_a_day_uses_hours(db):
    user = make_user(db)
    make_ddl(db, user, NOW + timedelta(hours=22))                 # 明天早上 8 点
    assert scan(db, user) == 1
    assert titles(db, user) == ["⏰ 22小时后截止：数据结构作业"]


def test_done_ddls_and_bad_reminded_data_are_harmless(db):
    user = make_user(db)
    done = make_ddl(db, user, NOW + timedelta(hours=2), title="已交的")
    done.status = "done"
    broken = make_ddl(db, user, NOW + timedelta(hours=2), title="坏数据")
    broken.reminded = '{"7d": true}'
    db.commit()
    assert scan(db, user) == 1                                   # 只有坏数据那一条被提醒，扫描没有崩
    assert titles(db, user) == ["⏰ 2小时后截止：坏数据"]
    assert broken.reminded_list() == ["7d", "3d", "1d"]


# ---------------- 过期 ----------------

def test_overdue_is_announced_exactly_once(db):
    user = make_user(db)
    ddl = make_ddl(db, user, NOW - timedelta(hours=1))
    ddl_id = ddl.id

    assert scan(db, user) == 1
    note = notifications(db, user)[0]
    assert note.title == "已过期：数据结构作业"
    assert note.level == "urgent" and note.ddl_id == ddl_id
    assert db.get(DDL, ddl_id).reminded_list() == ["7d", "3d", "1d", "1h", "overdue"]

    assert scan(db, user, NOW + timedelta(minutes=1)) == 0
    assert scan(db, user, NOW + timedelta(days=1)) == 0
    assert len(notifications(db, user)) == 1


def test_long_expired_ddls_do_not_flood(db):
    user = make_user(db)
    make_ddl(db, user, NOW - timedelta(days=10))
    assert scan(db, user) == 0
    assert notifications(db, user) == []


# ---------------- 开关 ----------------

def mail_settings(monkeypatch) -> None:
    monkeypatch.setattr(reminders, "settings", SimpleNamespace(
        email_enabled=True, app_name="知南·Echo", smtp_host="smtp.test", smtp_port=465,
        smtp_user="noreply@test", smtp_password="secret"))


def test_notify_ddl_off_means_no_notification_and_no_email(db, monkeypatch):
    sent = []
    mail_settings(monkeypatch)
    monkeypatch.setattr(reminders, "_send_mail", lambda *a: sent.append(a))
    user = make_user(db, notify_ddl=False)
    user.email = "someone@test"
    db.commit()
    ddl = make_ddl(db, user, NOW + timedelta(hours=2))
    make_ddl(db, user, NOW - timedelta(minutes=5), title="过期的")
    add_review_plan(db, user, "数据结构", NOW)

    assert scan(db, user, NOW.replace(hour=9)) == 0
    assert notifications(db, user) == []
    assert sent == []
    assert db.get(DDL, ddl.id).reminded_list() == ["7d", "3d", "1d"]   # 档位照样记下，重新打开后不补发


def test_notify_ddl_true_by_default(db):
    user = make_user(db)                                         # 没有设置 = 默认开启
    make_ddl(db, user, NOW + timedelta(hours=2))
    assert scan(db, user) == 1


# ---------------- 每日复习提醒 ----------------

def add_review_plan(db, user, course, day, points=5, done=False):
    exam = Exam(user_id=user.id, course_name=course, exam_date=NOW + timedelta(days=10))
    db.add(exam)
    db.flush()
    topics = [{"chapter": "第1章", "section": "基础", "point": f"知识点{i}"} for i in range(points)]
    db.add(ReviewTask(user_id=user.id, exam_id=exam.id, day=day.replace(hour=13, minute=7),
                      topics=json.dumps(topics, ensure_ascii=False), done=done))
    db.commit()


def test_review_reminder_once_per_day(db):
    user = make_user(db)
    add_review_plan(db, user, "数据结构", NOW, points=5)

    assert scan(db, user, NOW.replace(hour=7, minute=59)) == 0    # 08:00 之前不发
    assert scan(db, user, NOW.replace(hour=8, minute=0)) == 1
    note = notifications(db, user)[0]
    assert note.title == "今日复习：数据结构 · 5 个知识点"
    assert note.level == "info" and note.ddl_id is None
    assert "数据结构" in note.body and "5 个知识点" in note.body

    assert scan(db, user, NOW.replace(hour=12)) == 0              # 当天后面的扫描不再发
    assert len(notifications(db, user)) == 1

    add_review_plan(db, user, "数据结构", NOW + timedelta(days=1), points=3)
    assert scan(db, user, NOW + timedelta(days=1)) == 1           # 第二天再发一次
    assert len(notifications(db, user)) == 2


def test_review_reminder_skips_done_tasks_and_lists_every_course(db):
    user = make_user(db)
    add_review_plan(db, user, "高等数学", NOW, points=2, done=True)
    assert scan(db, user) == 0
    add_review_plan(db, user, "数据结构", NOW, points=5)
    add_review_plan(db, user, "大学英语", NOW, points=4)
    assert scan(db, user) == 1
    note = notifications(db, user)[0]
    assert note.title == "今日复习：数据结构、大学英语 · 9 个知识点"
    assert "数据结构：5 个知识点" in note.body and "大学英语：4 个知识点" in note.body


def test_review_reminder_ignores_other_days(db):
    user = make_user(db)
    add_review_plan(db, user, "数据结构", NOW + timedelta(days=1))
    assert scan(db, user) == 0


# ---------------- 改期后重置 ----------------

def reload(db, ddl_id) -> DDL:
    db.expire_all()
    return db.get(DDL, ddl_id)


def test_reset_after_postponing_lets_stages_fire_again(db):
    user = make_user(db)
    ddl = make_ddl(db, user, NOW + timedelta(days=2))
    ddl_id = ddl.id
    assert scan(db, user) == 1
    assert reload(db, ddl_id).reminded_list() == ["7d", "3d"]

    ddl = reload(db, ddl_id)
    ddl.due_at = NOW + timedelta(days=10)                         # 推后 8 天
    assert reminders.reset_reminders(ddl, NOW) == []              # 两个档位都不在窗口里了
    db.commit()
    assert scan(db, user) == 0
    assert scan(db, user, NOW + timedelta(days=3)) == 1           # 还剩 7 天：一周前那一档重新提醒
    assert titles(db, user) == ["⏰ 2天后截止：数据结构作业", "⏰ 7天后截止：数据结构作业"]
    assert reload(db, ddl_id).reminded_list() == ["7d"]


def test_reset_keeps_stages_that_are_still_due(db):
    user = make_user(db)
    ddl_id = make_ddl(db, user, NOW + timedelta(days=2)).id
    scan(db, user)
    ddl = reload(db, ddl_id)
    ddl.due_at = NOW + timedelta(days=4)                          # 推后 2 天：仍在 7 天窗口内
    assert reminders.reset_reminders(ddl, NOW) == ["7d"]
    db.commit()
    assert scan(db, user) == 0                                    # 不会为了「3天后」再喊一次
    assert scan(db, user, NOW + timedelta(days=1)) == 1           # 还剩 3 天时才提醒
    assert titles(db, user)[-1] == "⏰ 3天后截止：数据结构作业"


def test_reset_clears_overdue_when_postponed(db):
    user = make_user(db)
    ddl_id = make_ddl(db, user, NOW - timedelta(hours=1)).id
    scan(db, user)
    assert reload(db, ddl_id).reminded_list()[-1] == "overdue"

    ddl = reload(db, ddl_id)
    ddl.due_at = NOW + timedelta(days=2)                          # 过期后改到两天后
    assert reminders.reset_reminders(ddl, NOW) == ["7d", "3d"]
    db.commit()
    assert scan(db, user) == 0
    assert len(notifications(db, user)) == 1

    ddl = reload(db, ddl_id)
    ddl.due_at = NOW + timedelta(hours=1)
    reminders.reset_reminders(ddl, NOW)
    db.commit()
    assert scan(db, user, NOW + timedelta(hours=2)) == 1          # 再次过期：还能再提醒一次，且只一次
    assert scan(db, user, NOW + timedelta(hours=3)) == 0
    assert titles(db, user) == ["已过期：数据结构作业"] * 2


def test_reset_keeps_overdue_while_still_expired(db):
    user = make_user(db)
    ddl_id = make_ddl(db, user, NOW - timedelta(hours=5)).id
    scan(db, user)
    ddl = reload(db, ddl_id)
    ddl.due_at = NOW - timedelta(hours=2)                         # 改了时间，但还是已经过期
    assert reminders.reset_reminders(ddl, NOW) == ["7d", "3d", "1d", "1h", "overdue"]
    db.commit()
    assert scan(db, user) == 0


# ---------------- 邮件与后台循环 ----------------

def test_email_is_sent_in_a_thread_and_does_not_block_the_loop(db, monkeypatch):
    calls = []
    main_thread = threading.current_thread().name

    def fake_send(to, subject, body):
        calls.append((threading.current_thread().name, to, subject))
    mail_settings(monkeypatch)
    monkeypatch.setattr(reminders, "_send_mail", fake_send)
    user = make_user(db)
    user.email = "student@test"
    db.commit()
    make_ddl(db, user, NOW + timedelta(hours=2))

    async def run():
        reminders.scan_and_notify(db, now=NOW)
        assert calls == []                                        # 扫描返回时邮件还没发：没有阻塞
        await asyncio.gather(*list(reminders._mail_tasks))
    asyncio.run(run())

    assert len(calls) == 1 and calls[0][0] != main_thread
    assert calls[0][1:] == ("student@test", "⏰ 2小时后截止：数据结构作业")
    assert len(notifications(db, user)) == 1
    assert not reminders._mail_tasks                             # 发完后不留引用


def test_smtp_failure_never_breaks_the_scan(db, monkeypatch, caplog):
    def boom(*args):
        raise smtplib.SMTPConnectError(421, b"server down")
    mail_settings(monkeypatch)
    monkeypatch.setattr(reminders, "_send_mail", boom)
    user = make_user(db)
    user.email = "student@test"
    db.commit()
    make_ddl(db, user, NOW + timedelta(hours=2))

    with caplog.at_level("WARNING"):
        reminders.scan_and_notify(db, now=NOW)                    # 有事件循环：线程里发，失败只记日志
        asyncio.run(reminders._send_mail_in_thread("a@b", "s", "b"))
        assert len(notifications(db, user)) == 1                 # 站内通知照发，扫描没有抛异常

        other = make_user(db)
        other.email = "other@test"
        db.commit()
        make_ddl(db, other, NOW + timedelta(hours=2))
        reminders.scan_and_notify(db, now=NOW)                    # 没有事件循环：就地发，失败同样只记日志
    assert len(notifications(db, other)) == 1
    assert "server down" in caplog.text
    assert "secret" not in caplog.text


def test_reminder_loop_waits_10s_then_scans_every_interval(monkeypatch):
    delays, scans = [], []
    session = SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(reminders, "scan_and_notify", lambda db: scans.append(db))

    async def fake_sleep(seconds):
        delays.append(seconds)
        if len(delays) == 3:
            raise asyncio.CancelledError()                        # 相当于服务关闭
    monkeypatch.setattr(reminders.asyncio, "sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(reminders.reminder_loop(lambda: session, interval_sec=60))
    assert delays == [10, 60, 60]
    assert scans == [session, session]
