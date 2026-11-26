"""产品级闭环升级与全学期真实感种子数据回归测试：
1. POST /api/files/note：站内新建 Markdown 笔记 / 助教回复一键存笔记（支持就地建课与完整向量索引）；
2. POST /api/files/upload：文件名识别 ddl_hint 透传 course_id / course；
3. POST /api/user/reset-demo：仅演示账号可用（普通用户 403），重置后拥有 6 门课 / 14 份多格式资料 /
   待办+逾期+已完成 DDL / 2 份进行中复习计划 / 2 段带真实文件引用的历史对话；
4. GET /api/auth/me 与 GET /api/user/profile 暴露 is_demo 标记；
5. Agent 工具：reschedule_review_plan（改期保进度并同步考试 DDL）与 manage_course（查/建/改/合并）。
"""
import json
import uuid
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.agent.tool_defs import TOOL_LABELS, build_tools
from app.database import SessionLocal
from app.main import app
from app.models import ChatMessage, ChatSession, Course, DDL, DocumentFile, Exam, ReviewTask, User
from app.security import create_token, hash_password
from app.services import ratelimit


@pytest.fixture()
def client():
    ratelimit._limiters.clear()
    with TestClient(app) as c:
        yield c
    ratelimit._limiters.clear()


def register_user(client: TestClient) -> dict:
    ratelimit._limiters.clear()
    uname = f"pp_{uuid.uuid4().hex[:8]}"
    r = client.post("/api/auth/register", json={
        "username": uname, "password": "Password123!", "nickname": "闭环测试",
    })
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    return {"username": uname, "headers": {"Authorization": f"Bearer {token}"}}


def test_create_note_with_inline_course_and_preview(client: TestClient):
    u = register_user(client)
    h = u["headers"]

    # 直接指定尚未创建的新课程名，一键落盘 .md 并入库建索引
    r = client.post("/api/files/note", json={
        "title": "红黑树五大性质与旋转总结",
        "course_name": "算法进阶",
        "doc_type": "笔记",
        "content": "## 核心性质\n- 根结点是黑色\n- 红色结点的子结点必须为黑色\n- 任一结点到其所有后代叶结点的简单路径包含相同数目的黑结点。",
    }, headers=h)
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["ok"] is True
    f = data["file"]
    assert f["filename"] == "红黑树五大性质与旋转总结.md"
    assert f["course"] == "算法进阶"
    assert f["course_id"] is not None
    assert f["chunk_count"] >= 1
    assert f["has_file"] is True

    # 详情接口可读取完整 Markdown（自动补齐 H1 标题）
    det = client.get(f"/api/files/{f['id']}", headers=h)
    assert det.status_code == 200
    assert "# 红黑树五大性质与旋转总结" in det.json()["content"]

    # 非法资料类型返回 400
    bad = client.post("/api/files/note", json={
        "title": "测试", "content": "正文内容", "doc_type": "非法类型",
    }, headers=h)
    assert bad.status_code == 400


def test_upload_ddl_hint_carries_course_id(client: TestClient):
    u = register_user(client)
    h = u["headers"]
    c = client.post("/api/courses", json={"name": "编译原理"}, headers=h)
    assert c.status_code == 200
    cid = c.json()["id"]

    future = datetime.now() + timedelta(days=5)
    fname = f"编译原理实验-{future.month}月{future.day}日截止.md"
    up = client.post(
        "/api/files/upload",
        data={"course_id": str(cid)},
        files={"files": (fname, "# 词法分析器\n请按期提交有限自动机实验代码。".encode("utf-8"), "text/markdown")},
        headers=h,
    )
    assert up.status_code == 200, up.text
    res = up.json()["results"][0]
    assert res["ok"] is True
    assert "ddl_hint" in res, res
    assert res["ddl_hint"]["course_id"] == cid
    assert res["ddl_hint"]["course"] == "编译原理"


def test_reset_demo_forbidden_for_normal_user_and_rich_for_demo1(client: TestClient):
    # 普通用户调用 reset-demo 必须被 403 拒绝，且 is_demo 为 False
    u = register_user(client)
    me = client.get("/api/auth/me", headers=u["headers"])
    assert me.status_code == 200 and me.json()["is_demo"] is False
    prof = client.get("/api/user/profile", headers=u["headers"])
    assert prof.status_code == 200 and prof.json()["is_demo"] is False

    forbid = client.post("/api/user/reset-demo", headers=u["headers"])
    assert forbid.status_code == 403

    # 确保 demo1 存在并用有效 token 登录调用 reset-demo
    db = SessionLocal()
    try:
        demo = db.query(User).filter_by(username="demo1").first()
        if demo is None:
            demo = User(username="demo1", password_hash=hash_password("echo123456"), nickname="小南")
            db.add(demo)
            db.commit()
            db.refresh(demo)
        demo_headers = {"Authorization": f"Bearer {create_token(demo.id, demo.created_at)}"}
    finally:
        db.close()

    me_demo = client.get("/api/auth/me", headers=demo_headers)
    assert me_demo.status_code == 200 and me_demo.json()["is_demo"] is True

    # 故意先破坏 demo1 数据（新建一条脏课程）
    client.post("/api/courses", json={"name": "临时垃圾课程"}, headers=demo_headers)

    # 执行一键重置
    r = client.post("/api/user/reset-demo", headers=demo_headers)
    assert r.status_code == 200, r.text
    summary = r.json()["summary"]
    assert summary["courses"] == 6, summary
    assert summary["files"] == 14, summary
    assert summary["exams"] == 2, summary
    assert summary["sessions"] == 2, summary

    # 校验 4 种真实文件格式齐备、所有课程非空、无临时脏课程
    courses = client.get("/api/courses", headers=demo_headers).json()["items"]
    cnames = {c["name"] for c in courses}
    assert "临时垃圾课程" not in cnames
    assert {"数据结构", "操作系统", "算法设计与分析", "计算机网络", "离散数学", "大学物理（下）"} == cnames
    assert all(c["file_count"] >= 2 for c in courses), courses

    files = client.get("/api/files", headers=demo_headers).json()["items"]
    assert {"pdf", "docx", "pptx", "md"} <= {f["file_type"] for f in files}
    assert all(f["course_id"] is not None for f in files)

    # 校验待办 / 逾期 / 已完成 DDL 均正常存在，且仪表盘能看到逾期与 2 份进行中复习计划
    dash = client.get("/api/dashboard", headers=demo_headers).json()
    assert dash["overdue_count"] >= 1
    assert len(dash["reviews"]) == 2
    assert all(rv["percent"] > 0 for rv in dash["reviews"]), dash["reviews"]

    done_ddls = client.get("/api/ddl?status=done", headers=demo_headers).json()["items"]
    assert len(done_ddls) >= 4

    # 校验历史对话里嵌的 sources 卡片指向真实存在的 file_id
    file_ids = {f["id"] for f in files}
    sessions = client.get("/api/chat/sessions", headers=demo_headers).json()
    assert len(sessions) == 2
    msgs = client.get(f"/api/chat/sessions/{sessions[0]['id']}/messages", headers=demo_headers).json()
    src_cards = [c for m in msgs for c in (m.get("cards") or []) if c.get("type") == "sources"]
    assert src_cards and all(it["file_id"] in file_ids for c in src_cards for it in c["data"]["items"])


def test_agent_tools_manage_course_and_reschedule_review_plan(client: TestClient):
    u = register_user(client)
    db = SessionLocal()
    try:
        user = db.query(User).filter_by(username=u["username"]).first()
        assert user is not None
        tools_by_name = {t.name: t for t in build_tools(db, user)}
        assert "manage_course" in tools_by_name and "manage_course" in TOOL_LABELS
        assert "reschedule_review_plan" in tools_by_name and "reschedule_review_plan" in TOOL_LABELS

        # 1) manage_course: create -> rename -> merge -> list
        mc = tools_by_name["manage_course"]
        res_c1 = mc.invoke({"action": "create", "name": "OS"})
        assert "已为你新建课程" in res_c1["reply"]
        res_c2 = mc.invoke({"action": "create", "name": "操作系统概论"})
        assert "已为你新建课程" in res_c2["reply"]
        res_ren = mc.invoke({"action": "rename", "name": "操作系统概论", "target_name": "操作系统"})
        assert "重命名为「操作系统」" in res_ren["reply"]
        res_mrg = mc.invoke({"action": "merge", "name": "OS", "target_name": "操作系统"})
        assert "合并到「操作系统」" in res_mrg["reply"]
        res_list = mc.invoke({"action": "list"})
        assert "操作系统" in res_list["reply"] and "OS" not in res_list["reply"]

        # 2) reschedule_review_plan: 保留已打卡进度并同步移动考试 DDL
        os_course = db.query(Course).filter_by(user_id=user.id, name="操作系统").first()
        assert os_course is not None
        today_d = date.today()
        old_exam = today_d + timedelta(days=6)
        new_exam = today_d + timedelta(days=12)
        exam = Exam(
            user_id=user.id, course_id=os_course.id, course_name="操作系统",
            exam_date=datetime(old_exam.year, old_exam.month, old_exam.day),
            knowledge_tree=json.dumps([
                {"chapter": "第3章 进程", "sections": [{"name": "同步", "points": ["信号量", "死锁", "调度"]}]}
            ], ensure_ascii=False),
        )
        db.add(exam)
        db.flush()
        db.add_all([
            ReviewTask(
                user_id=user.id, exam_id=exam.id,
                day=datetime(today_d.year, today_d.month, today_d.day),
                topics=json.dumps([{"chapter": "第3章 进程", "section": "同步", "point": "信号量"}], ensure_ascii=False),
                done=True, order_index=0,
            ),
            ReviewTask(
                user_id=user.id, exam_id=exam.id,
                day=datetime((today_d + timedelta(days=1)).year, (today_d + timedelta(days=1)).month, (today_d + timedelta(days=1)).day),
                topics=json.dumps([
                    {"chapter": "第3章 进程", "section": "同步", "point": "死锁"},
                    {"chapter": "第3章 进程", "section": "同步", "point": "调度"},
                ], ensure_ascii=False),
                done=False, order_index=1,
            ),
        ])
        db.add(DDL(
            user_id=user.id, course_id=os_course.id, title="操作系统 考试",
            due_at=datetime(old_exam.year, old_exam.month, old_exam.day, 9, 0),
            priority="high", source="review",
        ))
        db.commit()

        rr = tools_by_name["reschedule_review_plan"]
        out = rr.invoke({"course": "操作系统", "exam_date": new_exam.isoformat(), "hours_per_day": 3.0})
        assert "已打卡进度完整保留" in out["reply"], out
        assert out["cards"] and out["cards"][0]["data"]["exam_date"] == new_exam.isoformat()
        assert out["cards"][0]["data"]["progress"]["done_points"] == 1
        synced = db.query(DDL).filter_by(user_id=user.id, course_id=os_course.id, source="review").first()
        assert synced is not None and synced.due_at.date() == new_exam
    finally:
        db.close()
