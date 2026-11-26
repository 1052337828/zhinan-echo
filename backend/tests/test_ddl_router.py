"""DDL 路由的接口测试：增删改查、归属校验、过期时间、通知文字「预览 → 确认」、截图 OCR。

运行：cd backend && python -m pytest tests -q
"""
import io
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.database import SessionLocal, init_db
from app.main import app
from app.models import Course, DDL, DocumentFile, Exam, Notification, ReviewTask
from app.routers import ddl as ddl_route
from app.services import parser

client = TestClient(app)

# 一个最小的 PNG 文件头：OCR 引擎在测试里是替换掉的，只需要扩展名和内容非空
PNG = bytes.fromhex("89504e470d0a1a0a") + b"\x00" * 64
WEEKDAYS = "一二三四五六日"


def iso(days=0, hours=0) -> str:
    return (datetime.now().replace(microsecond=0) + timedelta(days=days, hours=hours)).isoformat()


def upload(user, name="notice.png", data=PNG, ctype="image/png"):
    return client.post("/api/ddl/ocr", headers=user["headers"],
                       files={"image": (name, io.BytesIO(data), ctype)})


def ddl_rows(user_id) -> list[DDL]:
    db = SessionLocal()
    try:
        return db.query(DDL).filter_by(user_id=user_id).order_by(DDL.due_at).all()
    finally:
        db.close()


@pytest.fixture(scope="module")
def users():
    """注册并登录两位用户，整个模块复用（注册接口按来源限流，少调几次）。"""
    init_db()
    out = []
    for n in (1, 2):
        name = f"ddl_{uuid.uuid4().hex[:10]}"                                 # 用户名只允许字母、数字、下划线、中文
        password = uuid.uuid4().hex
        tag = uuid.uuid4().int
        fwd = {"X-Forwarded-For": f"10.{n}.{tag % 250 + 1}.{tag // 250 % 250 + 1}"}   # 各占一个限流来源
        r = client.post("/api/auth/register", json={"username": name, "password": password}, headers=fwd)
        assert r.status_code == 200, r.text
        r = client.post("/api/auth/login", json={"username": name, "password": password}, headers=fwd)
        assert r.status_code == 200, r.text
        headers = {"Authorization": f"Bearer {r.json()['token']}"}
        me = client.get("/api/auth/me", headers=headers)
        assert me.status_code == 200, me.text
        out.append({"id": me.json()["id"], "name": name, "headers": headers})
    return out


@pytest.fixture()
def pair(users):
    """两位用户 (a, b)；每个测试开始前把他们名下的数据清空。"""
    db = SessionLocal()
    for u in users:
        db.query(Notification).filter_by(user_id=u["id"]).delete(synchronize_session=False)
        db.query(DDL).filter_by(user_id=u["id"]).delete(synchronize_session=False)
        db.query(Course).filter_by(user_id=u["id"]).delete(synchronize_session=False)
    db.commit()
    db.close()
    return users[0], users[1]


def add_course(user_id, name) -> int:
    db = SessionLocal()
    try:
        course = Course(user_id=user_id, name=name)
        db.add(course)
        db.commit()
        return course.id
    finally:
        db.close()


def create(a, **body):
    body.setdefault("title", "数据结构实验报告")
    body.setdefault("due_at", iso(days=2))
    return client.post("/api/ddl", headers=a["headers"], json=body)


def get_row(ddl_id) -> DDL:
    db = SessionLocal()
    try:
        return db.get(DDL, ddl_id)
    finally:
        db.close()


def set_row(ddl_id, **fields):
    db = SessionLocal()
    try:
        for key, value in fields.items():
            setattr(db.get(DDL, ddl_id), key, value)
        db.commit()
    finally:
        db.close()


# ---------------- 需要登录 ----------------

def test_ddl_endpoints_require_login():
    for method, path, kw in [("get", "/api/ddl", {}), ("post", "/api/ddl", {"json": {"title": "x", "due_at": iso(1)}}),
                             ("post", "/api/ddl/extract", {"json": {"text": "明天交作业"}}),
                             ("post", "/api/ddl/ocr", {"files": {"image": ("a.png", io.BytesIO(PNG), "image/png")}}),
                             ("patch", "/api/ddl/1", {"json": {"status": "done"}}), ("delete", "/api/ddl/1", {})]:
        assert client.request(method, path, **kw).status_code == 401, path


# ---------------- 新建 ----------------

def test_create_returns_board_fields_and_strips_title(pair):
    a, _ = pair
    r = create(a, title="  数据结构实验报告  ", due_at=iso(days=2), priority="high", detail="学到通")
    assert r.status_code == 200, r.text
    d = r.json()
    due = datetime.fromisoformat(d["due_at"])
    assert d["title"] == "数据结构实验报告"
    assert d["priority"] == "high" and d["status"] == "pending" and d["source"] == "manual"
    assert d["detail"] == "学到通" and d["course"] == "" and d["course_id"] is None
    assert d["weekday"] == f"周{WEEKDAYS[due.weekday()]}"
    assert isinstance(d["hours_left"], float) and 47.9 <= d["hours_left"] <= 48
    assert d["overdue"] is False and d["relative"] == "后天" and d["days_left"] == 2
    assert d["created_at"]


def test_create_defaults_priority_to_medium(pair):
    a, _ = pair
    r = create(a)
    assert r.status_code == 200, r.text
    assert r.json()["priority"] == "medium"


def test_create_accepts_utc_due_time_and_converts_to_local(pair):
    a, _ = pair
    due_utc = (datetime.now(timezone.utc) + timedelta(days=3)).replace(microsecond=0)
    r = create(a, due_at=due_utc.isoformat().replace("+00:00", "Z"))
    assert r.status_code == 200, r.text
    assert datetime.fromisoformat(r.json()["due_at"]) == due_utc.astimezone().replace(tzinfo=None)


@pytest.mark.parametrize("body", [
    {"title": "   ", "due_at": iso(days=1)},
    {"title": "标" * 61, "due_at": iso(days=1)},
    {"title": "作业", "priority": "urgent", "due_at": iso(days=1)},
    {"title": "作业", "due_at": "不是时间"},
    {"title": "作业"},
])
def test_create_rejects_invalid_input(pair, body):
    a, _ = pair
    r = client.post("/api/ddl", headers=a["headers"], json=body)
    assert r.status_code == 422, r.text
    assert ddl_rows(a["id"]) == []


def test_create_rejects_due_time_in_the_past(pair):
    a, _ = pair
    for due in ("2020-01-01T00:00:00", (datetime.now() - timedelta(minutes=5)).isoformat()):
        r = create(a, due_at=due)
        assert r.status_code == 400, r.text
        assert r.json()["detail"] == "截止时间已经过去"
    assert ddl_rows(a["id"]) == []


def test_course_must_be_your_own(pair):
    a, b = pair
    foreign = add_course(b["id"], "别人的课")
    r = create(a, course_id=foreign)
    assert r.status_code == 404 and r.json()["detail"] == "课程不存在"
    r = create(a, course_id=99999999)
    assert r.status_code == 404 and r.json()["detail"] == "课程不存在"
    assert ddl_rows(a["id"]) == [] and ddl_rows(b["id"]) == []

    mine = add_course(a["id"], "数据结构")
    r = create(a, course_id=mine)
    assert r.status_code == 200, r.text
    assert r.json()["course"] == "数据结构" and r.json()["course_id"] == mine


# ---------------- 列表 ----------------

def test_list_filters_status_and_flags_overdue(pair):
    a, _ = pair
    soon = create(a, title="快到了", due_at=iso(hours=3)).json()
    later = create(a, title="还早", due_at=iso(days=6)).json()
    # 已过期 / 已完成的任务接口不允许直接建（过期时间会被拒），直接写库模拟看板里已有的旧任务
    overdue = DDL(user_id=a["id"], title="过期没交", due_at=datetime.now() - timedelta(hours=5))
    done = DDL(user_id=a["id"], title="交过的", due_at=datetime.now() - timedelta(days=1), status="done")
    db = SessionLocal()
    db.add_all([overdue, done])
    db.commit()
    overdue_id, done_id = overdue.id, done.id
    db.close()

    r = client.get("/api/ddl", headers=a["headers"])
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [i["id"] for i in items] == [overdue_id, soon["id"], later["id"]]       # 默认只看待办，按截止时间排序
    assert [i["overdue"] for i in items] == [True, False, False]
    assert items[0]["hours_left"] < 0 and "已过" in items[0]["relative"]
    assert items[1]["weekday"] == f"周{WEEKDAYS[datetime.fromisoformat(soon['due_at']).weekday()]}"

    assert [i["id"] for i in client.get("/api/ddl?status=done", headers=a["headers"]).json()["items"]] == [done_id]
    assert client.get("/api/ddl?status=done", headers=a["headers"]).json()["items"][0]["overdue"] is False
    assert len(client.get("/api/ddl?status=all", headers=a["headers"]).json()["items"]) == 4
    assert client.get("/api/ddl?status=bogus", headers=a["headers"]).status_code == 422


def test_list_only_shows_your_own_tasks(pair):
    a, b = pair
    create(a, title="a 的任务")
    assert [i["title"] for i in client.get("/api/ddl?status=all", headers=b["headers"]).json()["items"]] == []


# ---------------- 修改 ----------------

def test_patch_updates_fields_and_can_move_out_of_course(pair):
    a, _ = pair
    course_id = add_course(a["id"], "数据结构")
    ddl_id = create(a, course_id=course_id).json()["id"]
    r = client.patch(f"/api/ddl/{ddl_id}", headers=a["headers"],
                     json={"title": " 改名 ", "detail": "补充说明", "priority": "low"})
    assert r.status_code == 200, r.text
    assert r.json()["title"] == "改名" and r.json()["detail"] == "补充说明" and r.json()["priority"] == "low"
    assert r.json()["course"] == "数据结构"                                  # 没带 course_id：不动
    r = client.patch(f"/api/ddl/{ddl_id}", headers=a["headers"], json={"course_id": None})
    assert r.status_code == 200 and r.json()["course"] == "" and r.json()["course_id"] is None


def test_patch_due_time_recomputes_reminders(pair):
    a, _ = pair
    ddl_id = create(a).json()["id"]
    set_row(ddl_id, reminded='["7d", "3d"]')                                 # 已经提醒过「一周后」「3天后」
    r = client.patch(f"/api/ddl/{ddl_id}", headers=a["headers"], json={"due_at": iso(days=10)})
    assert r.status_code == 200, r.text
    assert datetime.fromisoformat(r.json()["due_at"]) == datetime.fromisoformat(iso(days=10))
    assert json.loads(get_row(ddl_id).reminded) == []                        # 推后到 10 天外：两个档位都可以重新提醒


def test_patch_due_time_in_the_past_is_rejected_but_unchanged_past_time_is_fine(pair):
    a, _ = pair
    ddl_id = create(a).json()["id"]
    set_row(ddl_id, due_at=datetime.now() - timedelta(hours=1), reminded="[]")   # 模拟已经过期的任务
    r = client.patch(f"/api/ddl/{ddl_id}", headers=a["headers"], json={"due_at": "2020-01-01T00:00:00"})
    assert r.status_code == 400 and r.json()["detail"] == "截止时间已经过去"
    r = client.patch(f"/api/ddl/{ddl_id}", headers=a["headers"],
                     json={"title": "过期后改个名字", "due_at": get_row(ddl_id).due_at.isoformat()})
    assert r.status_code == 200, r.text                                      # 时间没变：只是改名字，不拦
    assert r.json()["title"] == "过期后改个名字" and r.json()["overdue"] is True


def test_patch_status_done_marks_notifications_read_and_reopen_resets_reminders(pair):
    a, _ = pair
    ddl_id = create(a).json()["id"]
    db = SessionLocal()
    n1 = Notification(user_id=a["id"], ddl_id=ddl_id, level="urgent", title="⏰ 明天截止：x", body="")
    n2 = Notification(user_id=a["id"], ddl_id=None, level="info", title="和任务无关的通知", body="")
    db.add_all([n1, n2])
    db.commit()
    n1_id, n2_id = n1.id, n2.id
    db.close()
    set_row(ddl_id, status="done", reminded='["7d", "3d", "1d", "1h"]')

    r = client.patch(f"/api/ddl/{ddl_id}", headers=a["headers"], json={"status": "pending"})
    assert r.status_code == 200 and r.json()["status"] == "pending"
    assert json.loads(get_row(ddl_id).reminded) == ["7d", "3d"]              # 重新打开：还没到的档位可以重新提醒

    r = client.patch(f"/api/ddl/{ddl_id}", headers=a["headers"], json={"status": "done"})
    assert r.status_code == 200 and r.json()["status"] == "done"
    db = SessionLocal()
    assert db.get(Notification, n1_id).read is True and db.get(Notification, n2_id).read is False
    db.close()
    assert client.patch(f"/api/ddl/{ddl_id}", headers=a["headers"],
                        json={"status": "finished"}).status_code == 422
    assert client.patch(f"/api/ddl/{ddl_id}", headers=a["headers"],
                        json={"priority": "very-high"}).status_code == 422
    assert client.patch(f"/api/ddl/{ddl_id}", headers=a["headers"],
                        json={"title": "  "}).status_code == 422


def test_patch_cannot_touch_other_users_course_or_task(pair):
    a, b = pair
    foreign_course = add_course(b["id"], "别人的课")
    ddl_id = create(a).json()["id"]
    r = client.patch(f"/api/ddl/{ddl_id}", headers=a["headers"], json={"course_id": foreign_course})
    assert r.status_code == 404 and r.json()["detail"] == "课程不存在"
    assert get_row(ddl_id).course_id is None

    for method in ("patch", "delete"):
        r = client.request(method, f"/api/ddl/{ddl_id}", headers=b["headers"], json={"title": "偷改"})
        assert r.status_code == 404 and r.json()["detail"] == "任务不存在"
    assert client.patch("/api/ddl/99999999", headers=a["headers"], json={"title": "x"}).status_code == 404
    assert get_row(ddl_id).title == "数据结构实验报告"


# ---------------- 删除 ----------------

def test_delete_removes_task_and_its_notifications_only(pair):
    a, b = pair
    ddl_id = create(a).json()["id"]
    other_id = create(a, title="另一条任务").json()["id"]
    db = SessionLocal()
    mine = [Notification(user_id=a["id"], ddl_id=ddl_id, title="这条任务的提醒", body="") for _ in range(2)]
    keep = [Notification(user_id=a["id"], ddl_id=None, title="和任务无关", body=""),
            Notification(user_id=a["id"], ddl_id=other_id, title="别的任务的提醒", body="")]
    theirs = Notification(user_id=b["id"], ddl_id=ddl_id, title="别人名下的脏数据", body="")
    db.add_all(mine + keep + [theirs])
    db.commit()
    ids = [n.id for n in mine + keep] + [theirs.id]
    db.close()

    assert client.delete(f"/api/ddl/{ddl_id}", headers=b["headers"]).status_code == 404    # 不能删别人的
    r = client.delete(f"/api/ddl/{ddl_id}", headers=a["headers"])
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert client.delete(f"/api/ddl/{ddl_id}", headers=a["headers"]).status_code == 404

    db = SessionLocal()
    assert db.get(DDL, ddl_id) is None and db.get(DDL, other_id) is not None
    assert all(db.get(Notification, i) is None for i in ids[:2])                        # 这条任务的通知一起删了
    assert all(db.get(Notification, i) is not None for i in ids[2:])                    # 其余通知原样保留
    db.close()


# ---------------- 通知文字提取：先预览 ----------------

def notice() -> str:
    d1 = datetime.now() + timedelta(days=40)
    d2 = datetime.now() + timedelta(days=45)
    return (f"数据结构实验报告请于 {d1.year}年{d1.month}月{d1.day}日 18:00 前提交至学习通。\n"
            f"高等数学作业 {d2.year}年{d2.month}月{d2.day}日 22:00 截止。\n"
            f"物理实验报告 2月30日 交。\n"
            f"旧作业 2020年1月1日 交。\n"
            f"祝大家学习顺利！")


def preview(a, text):
    r = client.post("/api/ddl/extract", headers=a["headers"], json={"text": text})
    assert r.status_code == 200, r.text
    data = r.json()
    return data, {it["title"]: it for it in data["items"]}


def test_extract_preview_writes_nothing_and_flags_invalid_stale_duplicate(pair):
    a, _ = pair
    d1 = datetime.now() + timedelta(days=40)
    create(a, title="数据结构实验报告", due_at=f"{d1:%Y-%m-%d}T18:00:00")     # 已经有一条一模一样的
    before = [d.id for d in ddl_rows(a["id"])]

    data, by_title = preview(a, notice())
    assert len(data["items"]) == 4 and data["count"] == 2
    assert data["message"] == "识别到 2 条截止任务，确认后加入看板"
    assert by_title["数据结构实验报告"]["duplicate"] is True                    # 同名同时间：已经有了
    assert by_title["高等数学作业"]["duplicate"] is False
    assert by_title["物理实验报告"]["invalid"] == "2月30日" and by_title["物理实验报告"]["due_at"] == ""
    assert by_title["旧作业 交"]["stale"] is True
    assert all(it["source"] == "text" for it in data["items"])
    assert [d.id for d in ddl_rows(a["id"])] == before                          # 预览：一条都没写库


def test_extract_preview_messages(pair):
    a, _ = pair
    data, _ = preview(a, "这学期的课程表已经公布，请自行查看。")
    assert data == {"items": [], "count": 0, "message": "没有识别到包含截止时间的任务，请确认文字里有日期和时间"}
    data, _ = preview(a, "旧作业 2020年1月1日 交。物理实验报告 2月30日 交。")
    assert data["count"] == 0 and len(data["items"]) == 2
    assert data["message"] == "识别到的截止时间无效或已经过去，没有可以添加的任务"
    assert client.post("/api/ddl/extract", headers=a["headers"], json={"text": "x"}).status_code == 422


def test_extract_needs_text_or_committed_items(pair):
    a, _ = pair
    for body in ({}, {"text": None}, {"items": None}):
        r = client.post("/api/ddl/extract", headers=a["headers"], json=body)
        assert r.status_code == 400, r.text
        assert "text" in r.json()["detail"]
    r = client.post("/api/ddl/extract", headers=a["headers"], json={"items": [], "commit": True})
    assert r.status_code == 200 and r.json()["count"] == 0                    # 用户一条都没勾：什么都不加，不算出错


# ---------------- 通知文字 / 截图提取：确认后入库 ----------------

def candidates(a) -> list[dict]:
    _, by_title = preview(a, notice())
    return list(by_title.values())


def test_extract_commit_creates_only_valid_items(pair):
    a, _ = pair
    items = candidates(a)
    for it in items:
        it.update({"duplicate": False, "year_rolled": False})                    # 预览结果原样带回来
    items[0].update({"course": "数据结构", "source": "ocr", "priority": "high"})  # 截图里识别到的，归到数据结构
    r = client.post("/api/ddl/extract", headers=a["headers"], json={"items": items, "commit": True})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 2
    assert data["message"].startswith("已添加 2 条截止任务")
    assert len(data["skipped"]) == 2
    assert any("日期无效" in s and "物理实验报告" in s for s in data["skipped"])
    assert any("已经过去" in s and "旧作业" in s for s in data["skipped"])
    created = {it["title"]: it for it in data["items"]}
    assert set(created) == {"数据结构实验报告", "高等数学作业"}
    assert all("weekday" in it and "hours_left" in it and "overdue" in it for it in data["items"])   # 看板行的格式
    assert created["数据结构实验报告"]["course"] == "数据结构"
    assert created["数据结构实验报告"]["source"] == "ocr" and created["数据结构实验报告"]["priority"] == "high"
    assert created["高等数学作业"]["source"] == "text" and created["高等数学作业"]["course"] == ""
    rows = ddl_rows(a["id"])
    assert sorted(d.title for d in rows) == ["数据结构实验报告", "高等数学作业"]  # 无效、过期的都没进库


def test_extract_commit_skips_duplicates_and_tampered_items(pair):
    a, _ = pair
    items = candidates(a)
    r = client.post("/api/ddl/extract", headers=a["headers"], json={"items": items, "commit": True})
    assert r.json()["count"] == 2

    items = candidates(a)                                                        # 同一批再提交一次：全都已存在
    stale = next(it for it in items if it["title"].startswith("旧作业"))
    stale["stale"] = False                                                       # 把「已过期」的标记抹掉也没用
    bad = dict(items[0], title="时间格式不对", due_at="明天下午")
    r = client.post("/api/ddl/extract", headers=a["headers"], json={"items": items + [bad], "commit": True})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 0 and data["items"] == []
    assert data["message"].startswith("没有添加任何任务")
    assert sum("已经存在" in s for s in data["skipped"]) == 2
    assert any("已经过去" in s for s in data["skipped"]) and any("日期无效" in s for s in data["skipped"])
    assert len(ddl_rows(a["id"])) == 2


# ---------------- 截图 OCR ----------------

@pytest.mark.skipif(parser._ocr_available(), reason="这台机器装了 OCR 引擎，没有引擎的分支另测")
def test_ocr_without_engine_is_503_with_a_helpful_message(pair):
    a, _ = pair
    r = upload(a, name="notice.jpg")
    assert r.status_code == 503
    assert r.json()["detail"] == ddl_route._OCR_UNAVAILABLE
    assert "VISION_MODEL" in r.json()["detail"] and "粘贴通知提取" in r.json()["detail"]
    assert ddl_rows(a["id"]) == []


def test_ocr_rejects_bad_extension_and_oversized_images(pair, monkeypatch):
    a, _ = pair
    for name in ("notice.gif", "notice.exe", "notice", "notice.bmp"):
        r = upload(a, name=name)
        assert r.status_code == 400, name
    monkeypatch.setattr(ddl_route, "_OCR_MAX_BYTES", 16)
    r = upload(a, data=b"x" * 17)
    assert r.status_code == 400 and "10MB" in r.json()["detail"]
    r = upload(a, data=b"")
    assert r.status_code == 400
    assert ddl_rows(a["id"]) == []


def test_ocr_preview_uses_the_engine_in_a_thread_and_writes_nothing(pair, monkeypatch):
    a, _ = pair
    seen = []

    def fake_ocr(path):
        seen.append((path, __import__("threading").current_thread().name))
        with open(path, "rb") as f:
            assert f.read() == PNG                                   # 引擎拿到的就是上传的那张图
        return notice()
    monkeypatch.setattr(ddl_route, "_ocr_engine_ready", lambda: True)
    monkeypatch.setattr(parser, "_run_ocr_image", fake_ocr)

    r = upload(a)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 2 and len(data["items"]) == 4
    assert data["ocr_text"] == notice()[:1000]
    assert all(it["source"] == "ocr" for it in data["items"])
    assert data["message"] == "识别到 2 条截止任务，确认后加入看板"
    assert len(seen) == 1 and seen[0][1] != "MainThread"
    assert not os.path.exists(seen[0][0])                            # 临时图片已经删掉
    assert ddl_rows(a["id"]) == []                                   # 只预览，不写库

    r = client.post("/api/ddl/extract", headers=a["headers"],
                    json={"items": data["items"], "commit": True})   # 用户确认：截图识别的也走 /extract 入库
    assert r.status_code == 200 and r.json()["count"] == 2, r.text
    assert {d.source for d in ddl_rows(a["id"])} == {"ocr"}


def test_ocr_engine_failures_never_leak_exception_text(pair, monkeypatch):
    a, _ = pair
    seen = []

    def broken(path):
        seen.append(path)
        raise RuntimeError("paddle exploded at /srv/secret/model, token=abc123")
    monkeypatch.setattr(ddl_route, "_ocr_engine_ready", lambda: True)
    monkeypatch.setattr(parser, "_run_ocr_image", broken)
    r = upload(a)
    assert r.status_code == 503
    assert "secret" not in r.text and "abc123" not in r.text and "RuntimeError" not in r.text
    assert "文字识别失败" in r.json()["detail"]
    assert not os.path.exists(seen[0])

    def missing(path):
        seen.append(path)
        raise ImportError("No module named 'paddle'")
    monkeypatch.setattr(parser, "_run_ocr_image", missing)
    r = upload(a)
    assert r.status_code == 503 and r.json()["detail"] == ddl_route._OCR_UNAVAILABLE
    assert not os.path.exists(seen[-1])


def test_ocr_with_no_text_returns_an_empty_preview(pair, monkeypatch):
    a, _ = pair
    monkeypatch.setattr(ddl_route, "_ocr_engine_ready", lambda: True)
    monkeypatch.setattr(parser, "_run_ocr_image", lambda path: "   \n ")
    r = upload(a)
    assert r.status_code == 200, r.text
    assert r.json() == {
        "ocr_text": "", "items": [], "count": 0, "engine": "paddleocr", "message": "图片中没有识别到文字"
    }


# ---------------- 顺手确认：别的表不会被 DDL 接口误伤 ----------------

def test_ddl_delete_keeps_unrelated_rows(pair):
    a, _ = pair
    ddl_id = create(a).json()["id"]
    db = SessionLocal()
    exam = Exam(user_id=a["id"], course_name="数据结构", exam_date=datetime.now() + timedelta(days=20))
    db.add(exam)
    db.flush()
    db.add(ReviewTask(user_id=a["id"], exam_id=exam.id, day=datetime.now(), topics="[]"))
    db.add(DocumentFile(user_id=a["id"], filename="笔记.txt", size=1))
    db.commit()
    db.close()
    assert client.delete(f"/api/ddl/{ddl_id}", headers=a["headers"]).status_code == 200
    db = SessionLocal()
    assert db.query(Exam).filter_by(user_id=a["id"]).count() == 1
    assert db.query(ReviewTask).filter_by(user_id=a["id"]).count() == 1
    assert db.query(DocumentFile).filter_by(user_id=a["id"]).count() == 1
    db.close()
