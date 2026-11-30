"""复习计划、导出、日历订阅的接口测试（按比赛要求的「复习清单生成」和「导出为 iCal / CSV / Markdown」）。

运行：cd backend && python -m pytest tests -q
"""
import io
import re
import uuid
import zipfile
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.database import SessionLocal, init_db
from app.main import app
from app.models import DDL

client = TestClient(app)


def iso(days=0, hour=23, minute=59) -> str:
    d = datetime.now() + timedelta(days=days)
    return d.replace(hour=hour, minute=minute, second=0, microsecond=0).isoformat()


def dstr(days=0) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


@pytest.fixture(scope="module")
def users():
    """两位用户，各自占一个限流来源。"""
    init_db()
    out = []
    for n in (1, 2):
        name = f"rev_{uuid.uuid4().hex[:10]}"
        password = uuid.uuid4().hex
        tag = uuid.uuid4().int
        fwd = {"X-Forwarded-For": f"172.16.{tag % 250 + 1}.{tag // 250 % 250 + 1}"}
        assert client.post("/api/auth/register", json={"username": name, "password": password}, headers=fwd).status_code == 200
        token = client.post("/api/auth/login", json={"username": name, "password": password}, headers=fwd).json()["token"]
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
        out.append({"id": me["id"], "headers": {"Authorization": f"Bearer {token}"}})
    return out[0], out[1]


@pytest.fixture()
def course(users):
    a, _ = users
    r = client.post("/api/courses", json={"name": f"课程{uuid.uuid4().hex[:6]}"}, headers=a["headers"])
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ---------------- 复习计划 ----------------

def test_plan_today_is_allowed_and_past_is_rejected(course, users):
    a, _ = users
    today = client.post("/api/review/plan", json={"course_id": course, "exam_date": dstr(0)}, headers=a["headers"])
    assert today.status_code == 201, today.text
    assert today.json()["exam_date"] == dstr(0) and today.json()["days"]
    past = client.post("/api/review/plan", json={"course_id": course, "exam_date": dstr(-3)}, headers=a["headers"])
    assert past.status_code == 400 and "已经过去" in past.json()["detail"]
    bad = client.post("/api/review/plan", json={"course_id": course, "exam_date": "2026-02-30"}, headers=a["headers"])
    assert bad.status_code == 400
    client.delete(f"/api/review/{today.json()['exam_id']}", headers=a["headers"])


def test_plan_duplicates_need_replace(course, users):
    a, _ = users
    first = client.post("/api/review/plan", json={"course_id": course, "exam_date": dstr(20)}, headers=a["headers"])
    assert first.status_code == 201
    again = client.post("/api/review/plan", json={"course_id": course, "exam_date": dstr(20)}, headers=a["headers"])
    assert again.status_code == 409, again.text                           # 已有计划：不能悄悄再建一份
    replaced = client.post("/api/review/plan", json={"course_id": course, "exam_date": dstr(20), "replace": True},
                           headers=a["headers"])
    assert replaced.status_code in (200, 201)                             # 替换后的计划（200）或新建（201）
    plans = [e for e in client.get("/api/review", headers=a["headers"]).json()["items"] if e["course_id"] == course]
    assert len(plans) == 1


def test_plan_structure_learn_then_review(course, users):
    """每个知识点先学一遍，之后再按间隔回顾；回顾一定排在学它之后、考试之前。"""
    a, _ = users
    plan = client.post("/api/review/plan", json={"course_id": course, "exam_date": dstr(14)}, headers=a["headers"]).json()
    from app.services.review import is_learn
    learned: dict[str, str] = {}
    for day in plan["days"]:
        assert day["date"] <= plan["exam_date"]
        for topic in day["topics"]:
            if topic.get("review"):
                continue
            if not is_learn(topic):
                continue                                   # 「考前回顾」「缓冲」这类提示项不是知识点
            key = f"{topic.get('chapter')}|{topic.get('point')}"
            learned.setdefault(key, day["date"])
    for day in plan["days"]:                               # 回顾一定排在「学它」之后
        for topic in day["topics"]:
            if topic.get("review"):
                key = f"{topic.get('chapter')}|{topic.get('point')}"
                assert key in learned and learned[key] < day["date"], "回顾排在学它之前"
    assert learned, "计划里一个知识点都没有"
    assert plan["progress"]["total_points"] == len(learned)
    assert plan["days"][-1]["date"] == plan["exam_date"]


def test_ticking_a_day_rebalances_the_rest(course, users):
    a, _ = users
    plan = client.post("/api/review/plan", json={"course_id": course, "exam_date": dstr(12)}, headers=a["headers"]).json()
    before_total = sum(len(d["topics"]) for d in plan["days"])
    first = plan["days"][0]
    done = client.patch(f"/api/review/tasks/{first['task_id']}", json={"done": True}, headers=a["headers"])
    assert done.status_code == 200, done.text
    after = done.json()
    assert after["days"][0]["done"] is True
    assert after["days"][0]["task_id"] == first["task_id"]                # 过去几天的任务编号不变（界面正拿着它）
    learn_keys = {f"{t.get('chapter')}|{t.get('point')}" for d in after["days"] for t in d["topics"] if not t.get("review")}
    before_keys = {f"{t.get('chapter')}|{t.get('point')}" for d in plan["days"] for t in d["topics"] if not t.get("review")}
    assert learn_keys == before_keys, "重排不能丢掉知识点"
    assert after["progress"]["done_points"] >= 1
    undone = client.patch(f"/api/review/tasks/{first['task_id']}", json={"done": False}, headers=a["headers"])
    assert undone.status_code == 200 and undone.json()["days"][0]["done"] is False
    assert before_total > 0


def test_completed_warmup_is_not_repeated_the_next_day(course, users):
    """勾掉一个「预热」日之后，第二天的安排应该是原本第二天的预热，而不是把做完的那条再来一遍。"""
    a, _ = users
    plan = client.post("/api/review/plan", json={"course_id": course, "exam_date": dstr(14)}, headers=a["headers"]).json()
    day0, day1 = plan["days"][0], plan["days"][1]
    assert day1 and day0["task_id"] != day1["task_id"]
    done = client.patch(f"/api/review/tasks/{day0['task_id']}", json={"done": True}, headers=a["headers"]).json()
    nxt = done["days"][1]
    assert nxt["task_id"] == day1["task_id"]
    assert nxt["topics"] == day1["topics"], "完成后的第二天内容变了（做完的预热被重复排了）"


def test_today_endpoint_and_ownership(course, users):
    a, b = users
    plan = client.post("/api/review/plan", json={"course_id": course, "exam_date": dstr(9)}, headers=a["headers"]).json()
    items = client.get("/api/review/today", headers=a["headers"]).json()["items"]
    mine = [i for i in items if i["exam_id"] == plan["exam_id"]]
    assert mine and mine[0]["date"] == dstr(0) and all(i["date"] == dstr(0) for i in items)
    task_id = plan["days"][0]["task_id"]
    assert client.patch(f"/api/review/tasks/{task_id}", json={"done": True}, headers=b["headers"]).status_code == 404
    assert client.delete(f"/api/review/{plan['exam_id']}", headers=b["headers"]).status_code == 404
    assert all(e["exam_id"] != plan["exam_id"] for e in client.get("/api/review", headers=b["headers"]).json()["items"])


# ---------------- 导出 ----------------

def _seed_ddl(a, title="计网作业,第一版"):
    db = SessionLocal()
    try:
        row = DDL(user_id=a["id"], title=title, detail="=HYPERLINK(\"http://evil\")", due_at=datetime.now() + timedelta(days=3))
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def test_exports_in_three_formats(users):
    a, b = users
    ddl_id = _seed_ddl(a)
    try:
        ics = client.get("/api/export/ddl.ics", headers=a["headers"])
        assert ics.status_code == 200 and ics.headers["content-type"].startswith("text/calendar")
        body = ics.text
        assert body.count("\r\n") > 10 and "BEGIN:VEVENT" in body and "VALARM" in body
        assert "\n" not in body.replace("\r\n", "")                   # 行尾统一 CRLF
        assert all(len(line.encode()) <= 75 for line in body.split("\r\n")), "iCal 行超过 75 字节，没有折行"
        assert "计网作业" in body

        csv = client.get("/api/export/ddl.csv", headers=a["headers"])
        assert csv.status_code == 200 and csv.text.startswith("\ufeff")
        assert "'=HYPERLINK" in csv.text or "HYPERLINK" not in csv.text, "CSV 公式注入没有被中和"

        md = client.get("/api/export/ddl.md", headers=a["headers"])
        assert md.status_code == 200 and "计网作业" in md.text and md.headers["content-type"].startswith("text/markdown")
        for path in ("/api/export/files.csv", "/api/export/files.md"):
            assert client.get(path, headers=a["headers"]).status_code == 200
        # 别人拿不到我的导出
        assert "计网作业" not in client.get("/api/export/ddl.md", headers=b["headers"]).text
    finally:
        db = SessionLocal()
        db.delete(db.get(DDL, ddl_id)); db.commit(); db.close()


def test_review_exports_and_print_page(users):
    """导出复习计划：Markdown / iCal 能下载（中文名不报 500）；打印页里用户起的名字会被转义。"""
    from app.models import Course
    a, b = users
    db = SessionLocal()
    evil = Course(user_id=a["id"], name="<script>alert(1)</script>课")       # 用户自己起的服务名，当作不可信输入
    db.add(evil); db.commit()
    course_id = evil.id
    db.close()
    exam_id = client.post("/api/review/plan", json={"course_id": course_id, "exam_date": dstr(8)},
                          headers=a["headers"]).json()["exam_id"]
    for path in (f"/api/export/review-{exam_id}.md", f"/api/export/review-{exam_id}.ics"):
        r = client.get(path, headers=a["headers"])
        assert r.status_code == 200, path
        assert "filename*=UTF-8''" in r.headers.get("content-disposition", ""), "中文文件名要用 RFC 5987 编码"
    assert client.get(f"/api/export/review-{exam_id}.md", headers=b["headers"]).status_code == 404

    printed = client.get("/api/export/review-print", params={"exam_id": exam_id}, headers=a["headers"])
    assert printed.status_code == 200 and printed.headers["x-content-type-options"] == "nosniff"
    assert "<script>alert(1)</script>" not in printed.text and "&lt;script&gt;" in printed.text
    assert client.get("/api/export/review-print", params={"exam_id": exam_id}).status_code == 401
    assert client.get("/api/export/review-print", params={"exam_id": exam_id}, headers=b["headers"]).status_code == 404
    ticket = client.post("/api/tickets", json={"paths": ["/api/export/review-print"]}, headers=a["headers"]).json()["urls"]
    assert client.get(ticket["/api/export/review-print"] + f"&exam_id={exam_id}").status_code == 200   # 新标签页用票据打开
    assert client.delete(f"/api/review/{exam_id}", headers=a["headers"]).status_code == 200


def test_backup_zip_has_data_but_no_secrets(course, users):
    a, _ = users
    ddl_id = _seed_ddl(a, "备份测试任务")
    r = client.get("/api/export/backup.zip", headers=a["headers"])
    try:
        assert r.status_code == 200 and r.headers["content-type"].startswith("application/zip")
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            names = z.namelist()
            blob = b"".join(z.read(n) for n in names if n.endswith(".json")).decode("utf-8", "replace")
        assert any(n.endswith(".json") for n in names) and "备份测试任务" in blob
        assert "password_hash" not in blob and "pbkdf2" not in blob and "llm_api_key" not in blob
    finally:
        db = SessionLocal()
        db.delete(db.get(DDL, ddl_id)); db.commit(); db.close()


# ---------------- 日历订阅 ----------------

def test_calendar_subscribe_revoke_and_isolation(course, users):
    a, b = users
    ddl_id = _seed_ddl(a, "日历里的任务")
    try:
        sub = client.post("/api/calendar/subscribe", headers=a["headers"])
        assert sub.status_code == 200, sub.text
        path = re.sub(r"^https?://[^/]+", "", sub.json()["absolute_url"])
        feed = client.get(path)                                         # 日历软件带不了登录头：靠链接本身
        assert feed.status_code == 200 and "BEGIN:VCALENDAR" in feed.text and "日历里的任务" in feed.text
        assert feed.headers["cache-control"] == "no-cache"
        # 稳定的 UID：改期之后日历软件才能把同一条日程更新掉，而不是多出一条
        uid = re.search(r"UID:(\S+)", feed.text).group(1)
        db = SessionLocal()
        db.get(DDL, ddl_id).due_at = datetime.now() + timedelta(days=5); db.commit(); db.close()
        assert uid in client.get(path).text

        assert client.delete("/api/calendar/subscribe", headers=a["headers"]).json()["enabled"] is False
        assert client.get(path).status_code == 404                      # 注销后链接立刻失效
        assert client.get("/api/calendar/not-a-real-token.ics").status_code == 404
        other = client.post("/api/calendar/subscribe", headers=b["headers"]).json()["absolute_url"]
        other_feed = client.get(re.sub(r"^https?://[^/]+", "", other))
        assert "日历里的任务" not in other_feed.text, "订阅里出现了别人的任务"
    finally:
        db = SessionLocal()
        db.delete(db.get(DDL, ddl_id)); db.commit(); db.close()


def test_customized_review_tasks_stay_on_their_day(course, users, monkeypatch):
    owner, other = users
    headers = owner["headers"]

    async def knowledge_tree(*args, **kwargs):
        return [{"chapter": "二叉树", "sections": [{"name": "深度优先", "points": [
            "先序遍历；中序遍历", "后序遍历",
        ]}]}]

    monkeypatch.setattr("app.services.review.build_knowledge_tree", knowledge_tree)
    created = client.post("/api/review/plan", json={"course_id": course, "exam_date": dstr(10)}, headers=headers)
    assert created.status_code == 201
    plan = created.json()
    assert [option["point"] for option in plan["topic_options"]] == ["先序遍历", "中序遍历", "后序遍历"]
    day = plan["days"][1]
    path = f"/api/review/tasks/{day['task_id']}/topics"
    edit = {"revision": day["revision"], "items": [
        {"kind": "knowledge", "index": 1}, {"kind": "custom", "point": "  手画一次遍历  "},
    ]}
    assert client.put(path, json=edit, headers=other["headers"]).status_code == 404

    saved = client.put(path, json=edit, headers=headers)
    assert saved.status_code == 200, saved.text
    customized = saved.json()["days"][1]
    assert customized["customized"]
    assert [topic["point"] for topic in customized["topics"]] == ["中序遍历", "手画一次遍历"]
    assert client.put(path, json=edit, headers=headers).status_code == 409

    first_day = plan["days"][0]
    rescheduled = client.patch(f"/api/review/tasks/{first_day['task_id']}", json={"done": True}, headers=headers)
    assert rescheduled.status_code == 200, rescheduled.text
    assert rescheduled.json()["days"][1] == customized

    cleared = client.put(path, json={"revision": customized["revision"], "items": []}, headers=headers)
    assert cleared.status_code == 200, cleared.text
    empty = cleared.json()["days"][1]
    assert empty["customized"] and empty["topics"] == []
    adjusted = client.patch(f"/api/review/{plan['exam_id']}", json={"hours_per_day": 3}, headers=headers)
    assert adjusted.status_code == 200
    assert adjusted.json()["days"][1] == empty


def test_exam_notice_previews_and_updates_existing_ddl(course, users):
    from app.models import Exam, Notification, ReviewTask

    owner, other = users
    headers = owner["headers"]
    old_date, new_date = dstr(9), dstr(6)
    response = client.post("/api/review/plan", headers=headers,
                           json={"course_id": course, "exam_date": old_date})
    assert response.status_code == 201, response.text
    plan = response.json()
    exam_id = plan["exam_id"]
    first, second = plan["days"][:2]
    with SessionLocal() as db:
        ddl = db.query(DDL).filter_by(user_id=owner["id"], course_id=course, source="review").one()
        ddl_id = ddl.id
        original_due = ddl.due_at
        ddl.reminded = '["7d"]'
        db.get(ReviewTask, first["task_id"]).done = True
        db.get(ReviewTask, second["task_id"]).customized = True
        db.commit()

    notice = f"群通知，{plan['course_name']}原定{old_date}考试，提前到{new_date}下午3点。"
    preview = client.post("/api/ddl/extract", headers=headers, json={"text": notice})
    assert preview.status_code == 200, preview.text
    payload = preview.json()
    assert payload["items"] == []
    change = payload["exam_change"]
    assert change["status"] == "preview"
    assert change["old_due_at"] == original_due.isoformat()
    assert change["new_due_at"] == f"{new_date}T15:00:00"
    assert change["changes"]
    assert first["date"] in change["completed_days"]
    assert second["date"] in change["customized_days"]
    confirmation = change["confirmation"]
    with SessionLocal() as db:
        assert db.get(Exam, exam_id).exam_date.date().isoformat() == old_date
        assert db.get(DDL, ddl_id).due_at == original_due

    path = "/api/ddl/exam-change/confirm"
    assert client.post(path, headers=other["headers"], json=confirmation).status_code == 404
    tampered = {**confirmation, "new_date": dstr(5)}
    assert client.post(path, headers=headers, json=tampered).status_code == 409
    result = client.post(path, headers=headers, json=confirmation)
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "applied"
    assert client.post(path, headers=headers, json=confirmation).json()["status"] == "already_applied"
    repeated = client.post("/api/ddl/extract", headers=headers, json={"text": notice})
    assert repeated.json()["exam_change"]["status"] == "already_applied"
    with SessionLocal() as db:
        assert db.get(Exam, exam_id).exam_date.date().isoformat() == new_date
        exams = db.query(DDL).filter_by(user_id=owner["id"], course_id=course, source="review").all()
        assert [(ddl.id, ddl.due_at.isoformat()) for ddl in exams] == [(ddl_id, f"{new_date}T15:00:00")]
        assert db.get(ReviewTask, first["task_id"]).topics_list() == first["topics"]
        assert db.get(ReviewTask, second["task_id"]).topics_list() == second["topics"]
        assert db.query(Notification).filter_by(user_id=owner["id"], ddl_id=ddl_id).count() == 1
        assert not any(task.day.date().isoformat() > new_date and not (task.done or task.customized)
                       for task in db.query(ReviewTask).filter_by(exam_id=exam_id))


def test_exam_notice_requires_disambiguation_and_an_up_to_date_preview(course, users):
    from app.models import Exam, ReviewTask

    owner, _ = users
    headers = owner["headers"]
    dates = (dstr(6), dstr(12))
    plans = [
        client.post("/api/review/plan", headers=headers, json={"course_id": course, "exam_date": date}).json()
        for date in dates
    ]
    course_name = plans[0]["course_name"]
    path = "/api/ddl/extract"
    ambiguous = client.post(path, headers=headers, json={"text": f"{course_name}考试改到{dstr(4)}。"}).json()
    assert ambiguous["exam_change"]["status"] == "needs_details"
    assert not ambiguous["items"]

    pending = client.post(path, headers=headers, json={
        "text": f"{course_name}原定{dates[0]}考试，现延期，具体日期另行通知。",
    }).json()
    assert pending["exam_change"]["status"] == "needs_details"
    assert not pending["items"]

    notice = f"{course_name}原定{dates[0]}考试，提前到{dstr(4)}。"
    response = client.post("/api/chat", headers=headers, json={"message": notice})
    assert response.status_code == 200, response.text
    card = response.json()["cards"][0]
    assert card["type"] == "exam_change"
    confirmation = card["data"]["confirmation"]

    with SessionLocal() as db:
        assert db.get(Exam, plans[0]["exam_id"]).exam_date.date().isoformat() == dates[0]
        task = db.get(ReviewTask, plans[0]["days"][0]["task_id"])
        task.done = True
        db.commit()
    result = client.post("/api/ddl/exam-change/confirm", headers=headers, json=confirmation)
    assert result.status_code == 409
    with SessionLocal() as db:
        assert db.get(Exam, plans[0]["exam_id"]).exam_date.date().isoformat() == dates[0]


@pytest.mark.parametrize("engine", ["vision", "paddleocr"])
def test_exam_notice_from_screenshot_reuses_the_preview(course, users, monkeypatch, engine):
    owner, _ = users
    headers = owner["headers"]
    old_date, new_date = dstr(8), dstr(5)
    created = client.post("/api/review/plan", headers=headers,
                          json={"course_id": course, "exam_date": old_date}).json()
    notice = f"{created['course_name']}原定{old_date}考试，\n提前到{new_date}。"

    async def recognize(*args, **kwargs):
        if engine == "vision":
            return {"text": notice, "items": [{"title": "考试", "due_at": f"{new_date} 09:00"}]}
        return None

    monkeypatch.setattr("app.routers.ddl.extract_ddl_from_image", recognize)
    monkeypatch.setattr("app.routers.ddl._ocr_engine_ready", lambda: True)
    monkeypatch.setattr("app.routers.ddl.parser._run_ocr_image", lambda _: notice)
    r = client.post("/api/ddl/ocr", headers=headers,
                    files={"image": ("notice.png", b"test screenshot", "image/png")})
    assert r.status_code == 200, r.text
    assert r.json()["engine"] == engine
    assert r.json()["items"] == []
    assert r.json()["exam_change"]["confirmation"]["new_date"] == new_date
