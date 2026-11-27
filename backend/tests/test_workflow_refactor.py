"""全站业务流程重构回归测试：
1. 课程全生命周期（增 / 查含计数 / 重命名同步标签与计划 / 合并去重 / 删除清标签）；
2. DDL 新增/编辑支持 course_name 就地建课；
3. 主页 dashboard_data 透出已逾期 DDL（overdue_ddl / overdue_count）；
4. 复习计划改期保进度（PATCH /api/review/{id}）+ 同步移动考试 DDL + 删除清理考试 DDL；
5. 每日复习提醒独立开关 notify_review 与 email_enabled 状态透出。
"""
import json
import uuid
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.database import SessionLocal
from app.main import app
from app.models import Course, DDL, DocumentFile, Exam, Notification, ReviewTask, User
from app.services import ratelimit, reminders


@pytest.fixture()
def client():
    ratelimit._limiters.clear()
    with TestClient(app) as c:
        yield c
    ratelimit._limiters.clear()


def register_user(client: TestClient) -> dict:
    ratelimit._limiters.clear()
    uname = f"wf_{uuid.uuid4().hex[:8]}"
    r = client.post("/api/auth/register", json={
        "username": uname, "password": "Password123!", "nickname": "流程测试",
    })
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    return {"username": uname, "headers": {"Authorization": f"Bearer {token}"}}


def test_course_full_lifecycle_rename_merge_delete(client: TestClient):
    u = register_user(client)
    h = u["headers"]

    # 创建两门重复语义课程
    c1 = client.post("/api/courses", json={"name": "高数"}, headers=h)
    c2 = client.post("/api/courses", json={"name": "高等数学"}, headers=h)
    assert c1.status_code == 200 and c2.status_code == 200
    c1_id, c2_id = c1.json()["id"], c2.json()["id"]

    # 给高数挂一条 DDL 与一份上传资料
    due = (datetime.now() + timedelta(days=3)).replace(microsecond=0).isoformat()
    ddl = client.post("/api/ddl", json={"title": "高数第3章习题", "due_at": due, "course_id": c1_id}, headers=h)
    assert ddl.status_code == 200
    up = client.post(
        "/api/files/upload",
        data={"course_id": str(c1_id)},
        files={"files": ("高数微积分笔记.md", "# 微积分\n极限与连续的定义与重要极限公式推导详解。".encode("utf-8"), "text/markdown")},
        headers=h,
    )
    assert up.status_code == 200 and up.json()["succeeded"] == 1
    file_id = up.json()["results"][0]["file"]["id"]

    # 查询课程计数
    listing = client.get("/api/courses", headers=h).json()["items"]
    c1_info = next(x for x in listing if x["id"] == c1_id)
    assert c1_info["file_count"] == 1
    assert c1_info["ddl_count"] == 1

    # 重命名 c1 并验证同步到文件标签
    ren = client.patch(f"/api/courses/{c1_id}", json={"name": "高数上"}, headers=h)
    assert ren.status_code == 200 and ren.json()["name"] == "高数上"
    detail = client.get(f"/api/files/{file_id}", headers=h).json()
    assert detail["course"] == "高数上" and detail["tags"]["course"] == "高数上"

    # 重名冲突返回 409
    dup = client.patch(f"/api/courses/{c1_id}", json={"name": "高等数学"}, headers=h)
    assert dup.status_code == 409

    # 合并 c1 -> c2，资料与 DDL 均归入 c2，c1 被删除
    m = client.post(f"/api/courses/{c1_id}/merge", json={"target_course_id": c2_id}, headers=h)
    assert m.status_code == 200
    assert m.json()["target"]["file_count"] == 1
    assert m.json()["target"]["ddl_count"] == 1
    assert client.get(f"/api/files/{file_id}", headers=h).json()["course"] == "高等数学"
    names = [x["name"] for x in client.get("/api/courses", headers=h).json()["items"]]
    assert "高数上" not in names and "高等数学" in names

    # 删除 c2：资料与 DDL 保留，转为未分类且 tags["course"] 清空
    rm = client.delete(f"/api/courses/{c2_id}", headers=h)
    assert rm.status_code == 200
    f_after = client.get(f"/api/files/{file_id}", headers=h).json()
    assert f_after["course_id"] is None and f_after["tags"]["course"] == ""


def test_ddl_and_upload_accept_course_name_inline(client: TestClient):
    u = register_user(client)
    h = u["headers"]

    due = (datetime.now() + timedelta(days=2)).replace(microsecond=0).isoformat()
    r = client.post("/api/ddl", json={
        "title": "概率论作业1", "detail": "交到学习通", "due_at": due, "course_name": "概率论与数理统计",
    }, headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["course"] == "概率论与数理统计"
    assert body["detail"] == "交到学习通"
    assert body["course_id"] is not None

    # 上传直接带 course_name 建新课
    up = client.post(
        "/api/files/upload",
        data={"course_name": "编译原理"},
        files={"files": ("词法分析笔记.md", "# 词法分析\n正则文法、NFA 转 DFA 与最小化算法总结。".encode("utf-8"), "text/markdown")},
        headers=h,
    )
    assert up.status_code == 200 and up.json()["succeeded"] == 1
    assert up.json()["results"][0]["file"]["course"] == "编译原理"


def test_dashboard_surfaces_overdue_ddls(client: TestClient):
    u = register_user(client)
    h = u["headers"]
    db = SessionLocal()
    try:
        user = db.query(User).filter_by(username=u["username"]).first()
        db.add(DDL(
            user_id=user.id,
            title="昨天忘交的实验报告",
            due_at=datetime.now() - timedelta(days=1, hours=2),
            priority="high",
            status="pending",
            source="manual",
        ))
        db.commit()
    finally:
        db.close()

    dash = client.get("/api/dashboard", headers=h).json()
    assert dash["overdue_count"] >= 1
    assert any(it["title"] == "昨天忘交的实验报告" and it["overdue"] is True for it in dash["overdue_ddl"])


def test_review_reschedule_preserves_progress_and_delete_cleans_synced_ddl(client: TestClient):
    u = register_user(client)
    h = u["headers"]
    cid = client.post("/api/courses", json={"name": "操作系统"}, headers=h).json()["id"]
    d1 = (datetime.now() + timedelta(days=8)).strftime("%Y-%m-%d")
    d2 = (datetime.now() + timedelta(days=14)).strftime("%Y-%m-%d")

    plan = client.post("/api/review/plan", json={"course_id": cid, "exam_date": d1, "hours_per_day": 2}, headers=h)
    assert plan.status_code == 201
    p = plan.json()
    exam_id = p["exam_id"]
    first_task = p["days"][0]

    # 先打卡第一天
    done_res = client.patch(f"/api/review/tasks/{first_task['task_id']}", json={"done": True}, headers=h)
    assert done_res.status_code == 200
    assert done_res.json()["progress"]["done_days"] >= 1

    # 改期到 d2：保留已打卡进度并同步移动考试 DDL
    patched = client.patch(f"/api/review/{exam_id}", json={"exam_date": d2, "hours_per_day": 3}, headers=h)
    assert patched.status_code == 200
    pb = patched.json()
    assert pb["exam_date"] == d2
    assert pb["progress"]["done_days"] >= 1
    ddls = client.get("/api/ddl?status=pending", headers=h).json()["items"]
    synced = [d for d in ddls if d["source"] == "review" and d["course_id"] == cid]
    assert len(synced) == 1 and synced[0]["due_at"].startswith(d2)

    # 删除计划并带 delete_exam_ddl=true：同步清理自动生成的考试 DDL
    rm = client.delete(f"/api/review/{exam_id}?delete_exam_ddl=true", headers=h)
    assert rm.status_code == 200
    ddls_after = client.get("/api/ddl?status=pending", headers=h).json()["items"]
    assert not any(d["source"] == "review" and d["course_id"] == cid for d in ddls_after)


def test_independent_notify_review_setting_and_email_flag(client: TestClient):
    u = register_user(client)
    h = u["headers"]

    s0 = client.get("/api/user/settings", headers=h).json()
    assert s0["notify_review"] is True
    assert "email_enabled" in s0 and isinstance(s0["email_enabled"], bool)

    # 关闭 DDL 提醒但保持开启每日复习提醒
    upd = client.patch("/api/user/settings", json={"notify_ddl": False, "notify_review": True}, headers=h)
    assert upd.status_code == 200
    assert upd.json()["settings"]["notify_ddl"] is False
    assert upd.json()["settings"]["notify_review"] is True

    db = SessionLocal()
    try:
        user = db.query(User).filter_by(username=u["username"]).first()
        now = datetime.now().replace(hour=9, minute=30, second=0, microsecond=0)
        db.add(DDL(user_id=user.id, title="即将截止任务", due_at=now + timedelta(hours=2), status="pending"))
        exam = Exam(user_id=user.id, course_name="计算机网络", exam_date=now + timedelta(days=5))
        db.add(exam)
        db.flush()
        db.add(ReviewTask(
            user_id=user.id, exam_id=exam.id, day=now,
            topics=json.dumps([{"chapter": "第1章", "section": "概述", "point": "OSI七层模型"}], ensure_ascii=False),
            done=False,
        ))
        db.commit()

        reminders.scan_and_notify(db, now)
        notis = db.query(Notification).filter_by(user_id=user.id).all()
        # DDL 通知被静默，但每日复习提醒独立发出
        assert len(notis) == 1
        assert notis[0].title.startswith("今日复习：")
    finally:
        db.close()


def test_chat_saves_mixed_attachments_and_ocr_candidates(client, monkeypatch):
    from io import BytesIO

    from PIL import Image

    from app.routers import chat

    headers = register_user(client)["headers"]
    image = BytesIO()
    Image.new("RGB", (40, 30), "white").save(image, format="PNG")
    due = (datetime.now() + timedelta(days=4)).isoformat()
    received = []

    async def fake_ocr(db, user, data, ext):
        label = f"考试 {len(received) + 1}"
        received.append(label)
        return {"ocr_text": label, "items": [{"title": label, "due_at": due}]}

    async def fake_agent(db, user, message, history, *, session_id, attachment_context):
        assert message == "按截图里的日期安排复习"
        context = json.loads(attachment_context)
        assert context["已入库文件"] == ["复习笔记.md"]
        assert [item["text"] for item in context["截图"]] == ["考试 1", "考试 2"]
        return {"reply": "已收到两份考试通知", "cards": []}

    monkeypatch.setattr(chat, "preview_ocr_image", fake_ocr)
    monkeypatch.setattr(chat, "run_agent", fake_agent)
    response = client.post("/api/chat/attachments", headers=headers,
                           data={"message": "按截图里的日期安排复习"}, files=[
        ("images", ("notice-a.png", image.getvalue(), "image/png")),
        ("images", ("notice-b.png", image.getvalue(), "image/png")),
        ("files", ("复习笔记.md", "# 数据结构\n二叉树的先序、中序、后序与层序遍历。".encode(), "text/markdown")),
    ])
    assert response.status_code == 200, response.text
    result = response.json()
    assert "已收到两份考试通知" in result["reply"]
    assert [card["type"] for card in result["cards"]] == ["files", "ddl_candidates"]
    assert len(result["cards"][1]["data"]["items"]) == 2

    session = result["session_id"]
    sessions = client.get("/api/chat/sessions", headers=headers).json()
    assert sessions[0]["id"] == session
    history = client.get(f"/api/chat/sessions/{session}/messages", headers=headers).json()
    assert history[0]["content"] == "按截图里的日期安排复习"
    attachments = history[0]["cards"][0]["data"]["items"]
    assert all(item["thumbnail"].startswith("data:image/jpeg;base64,") for item in attachments[:2])
    assert attachments[2]["file_id"] == result["cards"][0]["data"]["items"][0]["id"]
    assert history[1]["cards"] == result["cards"]

    other = register_user(client)["headers"]
    assert client.get(f"/api/chat/sessions/{session}/messages", headers=other).json() == []


def test_material_search_with_selected_model_survives_vector_failure(client, monkeypatch):
    import asyncio

    from app.agent import tools
    from app.services.retrieval import vector_store

    account = register_user(client)
    response = client.post("/api/files/upload", headers=account["headers"], files={
        "files": ("二叉树遍历.md", ("# 二叉树遍历\n"
                  "二叉树有四种遍历方式。先序访问根节点、左子树和右子树，中序先访问左子树，"
                  "后序最后访问根节点，层序按从上到下的顺序访问。").encode(), "text/markdown")
    })
    assert response.json()["succeeded"] == 1, response.text

    opts = {"model": "selected-model", "api_key": "test-model-key"}

    async def rewrite(prompt, *, model, api_key):
        assert model == opts["model"] and api_key == opts["api_key"]
        return {"query": "二叉树 遍历"}

    async def answer(messages, **kwargs):
        assert "[1]" in messages[1]["content"]
        return "二叉树有四种遍历方式。[1]"

    def failed_search(*args, **kwargs):
        raise RuntimeError("vector store unavailable")

    monkeypatch.setattr(tools, "user_llm_options", lambda user: opts)
    monkeypatch.setattr(tools, "llm_available", lambda user: True)
    monkeypatch.setattr(tools.llm, "chat_json", rewrite)
    monkeypatch.setattr(tools.llm, "chat", answer)
    monkeypatch.setattr(vector_store, "search", failed_search)
    with SessionLocal() as db:
        user = db.query(User).filter_by(username=account["username"]).one()
        result = asyncio.run(tools.handle_rag(db, user, "二叉树有哪些遍历方式？", {}))
    assert result["cards"][0]["data"]["items"][0]["filename"] == "二叉树遍历.md"
    assert opts["model"] == "selected-model"
