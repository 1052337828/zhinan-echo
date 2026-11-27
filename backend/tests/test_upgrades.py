"""Phase 2 升级能力专项测试：
1. 多模态视觉模型（VLM）识图提取 DDL 及自动回退 PaddleOCR；
2. Webhook 多平台手机推送（防 SSRF、脱敏存储、平台消息体、测试接口）；
3. DDL ↔ 资料库智能关联直达、提醒附带相关课件及 Webhook 触达；
4. 今日学业简报 & DDL 过载冲突预警（接口 + 智能体第 16 个工具）；
5. 考试 DDL ↔ 复习计划双向联动（自动同步防重 + 考试创建主动提议）；
6. 内置原创多格式演示资料（PDF 3页 / DOCX / PPTX / MD）真实生成与入库解析。
"""
import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.agent.tools import create_ddl
from app.database import Base, SessionLocal, engine
from app.main import app
from app.models import Chunk, Course, DDL, DocumentFile, Exam, Notification, User
from app.routers import ddl as ddl_route
from app.security import create_token, hash_password
from app.services import parser, reminders, seed, vision, webhook
from app.services.advisor import build_daily_briefing, related_files_for_ddl

Base.metadata.create_all(bind=engine)
client = TestClient(app)

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


@pytest.fixture
def user():
    name = f"upg_{uuid.uuid4().hex[:8]}"
    db = SessionLocal()
    u = User(username=name, password_hash=hash_password("TestPass123"), nickname=name)
    db.add(u)
    db.commit()
    db.refresh(u)
    uid, crt = u.id, u.created_at
    db.close()
    return {"id": uid, "name": name, "headers": {"Authorization": f"Bearer {create_token(uid, crt)}"}}


# ---------------- 1. 多模态视觉识图（VLM 优先 + 自动回退） ----------------

def test_vision_normalize_candidate_validates_dates_and_priority():
    now = datetime(2026, 5, 10, 10, 0)
    ok = vision._normalize_candidate(
        {"title": "计算机网络期末考试", "due_at": "2026-06-20 09:00", "priority": "weird", "course": "计网"},
        now,
    )
    assert ok is not None and ok["priority"] == "high" and not ok["stale"] and not ok["invalid"]

    bad = vision._normalize_candidate(
        {"title": "实验报告", "due_at": "2月30日", "detail": "2月30日前提交"},
        now,
    )
    assert bad is not None and bad["invalid"] and "2月30日" in bad["invalid"]

    stale = vision._normalize_candidate(
        {"title": "旧作业", "due_at": "2026-05-01 23:59"},
        now,
    )
    assert stale is not None and stale["stale"] is True


def test_ocr_endpoint_prefers_vlm_and_falls_back_to_paddleocr(user, monkeypatch):
    future = (datetime.now() + timedelta(days=4)).strftime("%Y-%m-%d 23:59")

    async def fake_vlm(data, mime="image/png", **kwargs):
        assert data == PNG_BYTES and mime == "image/png"
        return {
            "text": f"各位同学：数据库第4次作业请于 {future} 前提交。",
            "items": [{
                "title": "数据库第4次作业", "due_at": future, "detail": "群通知截图",
                "priority": "medium", "course": "数据库", "source": "ocr",
                "invalid": "", "stale": False, "year_rolled": False,
            }],
        }

    monkeypatch.setattr(ddl_route, "extract_ddl_from_image", fake_vlm)
    r = client.post(
        "/api/ddl/ocr",
        headers=user["headers"],
        files={"image": ("group_notice.png", PNG_BYTES, "image/png")},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["engine"] == "vision" and body["count"] == 1
    assert body["items"][0]["title"] == "数据库第4次作业"

    # VLM 调用失败（返回 None）时自动无缝回退到 PaddleOCR
    async def broken_vlm(*args, **kwargs):
        return None

    monkeypatch.setattr(ddl_route, "extract_ddl_from_image", broken_vlm)
    monkeypatch.setattr(ddl_route, "_ocr_engine_ready", lambda: True)
    monkeypatch.setattr(
        parser, "_run_ocr_image",
        lambda path: f"请大家在 {(datetime.now() + timedelta(days=5)):%Y-%m-%d} 20:00 前提交软件工程实验报告",
    )
    r2 = client.post(
        "/api/ddl/ocr",
        headers=user["headers"],
        files={"image": ("fallback.png", PNG_BYTES, "image/png")},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["engine"] == "paddleocr" and r2.json()["count"] == 1


def test_vision_fallback_on_unreadable_or_refusal(monkeypatch):
    """纯文本主模型拒绝识图、返回 readable=false 或 HTTP 400 时必须返回 None 以触发 PaddleOCR 回退。"""
    responses = [
        httpx.Response(400, json={"error": {"message": "image_url not supported"}}),
        httpx.Response(200, json={"choices": [{"message": {"content": '{"readable": false, "text": "", "items": []}'}}]}),
        httpx.Response(200, json={"choices": [{"message": {"content": '{"readable": true, "text": "抱歉，我无法查看图片，请提供文字内容。", "items": []}'}}]}),
    ]
    captured_models = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, headers=None):
            captured_models.append((url, (json or {}).get("model")))
            return responses.pop(0)

    monkeypatch.setattr(vision.httpx, "AsyncClient", FakeClient)
    opts = {"api_key": "sk-test-main", "api_base": "https://api.example.com/v1", "model": "deepseek-chat"}
    for _ in range(3):
        out = asyncio.run(vision.extract_ddl_from_image(PNG_BYTES, "image/png", user_opts=opts))
        assert out is None
    assert all(m == "deepseek-chat" for _, m in captured_models)


def test_ocr_subprocess_sanitizes_env_and_parses_json(monkeypatch, tmp_path):
    """独立 OCR_PYTHON 子进程不透传主服务密钥，且能从带噪声的 stdout 尾行正确解出 JSON 文本。"""
    fake_py = tmp_path / "python"
    fake_py.write_text("", encoding="utf-8")
    fake_py.chmod(0o755)
    monkeypatch.setattr(parser.settings, "ocr_python", str(fake_py))
    monkeypatch.setenv("LLM_API_KEY", "sk-secret-do-not-leak")
    monkeypatch.setenv("JWT_SECRET", "jwt-secret-do-not-leak")
    assert parser._ocr_available() is True

    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["env"] = kwargs.get("env") or {}
        return type("Res", (), {"stdout": "noise log\n" + json.dumps("第6章图论作业 12月3日截止") + "\n"})()

    monkeypatch.setattr(parser.subprocess, "run", fake_run)
    text = parser._run_ocr_image("/tmp/sample.png")
    assert text == "第6章图论作业 12月3日截止"
    assert seen["cmd"][0] == str(fake_py) and seen["cmd"][1].endswith("paddle_ocr.py")
    assert "LLM_API_KEY" not in seen["env"] and "JWT_SECRET" not in seen["env"]


# ---------------- 2. Webhook 手机推送与防 SSRF ----------------

@pytest.mark.parametrize("bad_url", [
    "http://open.feishu.cn/open-apis/bot/v2/hook/abc",
    "https://127.0.0.1/hook",
    "https://localhost:8080/hook",
    "https://10.0.0.1/hook",
    "https://192.168.1.10/hook",
    "https://169.254.169.254/latest/meta-data/",
    "https://100.100.100.200/latest/meta-data/",
    "https://100.64.0.5/hook",
    "https://service.local/hook",
    "https://db.internal/hook",
    "https://0x7f.1/hook",
    "https://open.feishu.cn/" + "a" * 520,
])
def test_webhook_rejects_ssrf_and_invalid_urls(bad_url):
    with pytest.raises(HTTPException) as exc:
        webhook.validate_webhook_url(bad_url)
    assert exc.value.status_code == 400


def test_webhook_platform_payloads_and_masking():
    feishu = "https://open.feishu.cn/open-apis/bot/v2/hook/secret-token-123456"
    plat, body = webhook.build_payload(feishu, "DDL 提醒", "高数作业今晚截止")
    assert plat == "飞书机器人" and body["msg_type"] == "text" and "高数作业" in body["content"]["text"]
    masked = webhook.mask_webhook_url(feishu)
    assert "open.feishu.cn" in masked and "secret-token" not in masked

    ding = "https://oapi.dingtalk.com/robot/send?access_token=abcdef123456"
    plat, body = webhook.build_payload(ding, "提醒", "内容")
    assert plat == "钉钉机器人" and body["msgtype"] == "text"

    wecom = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xyz987654"
    plat, body = webhook.build_payload(wecom, "提醒", "内容")
    assert plat == "企业微信机器人" and body["msgtype"] == "text"

    schan = "https://sctapi.ftqq.com/SCT123456.send"
    plat, body = webhook.build_payload(schan, "提醒", "内容")
    assert plat == "Server酱（微信）" and "title" in body and body["desp"] == "内容"


def test_webhook_settings_lifecycle_and_test_endpoint(user, monkeypatch):
    secret_hook = "https://open.feishu.cn/open-apis/bot/v2/hook/my-secret-998877"
    # 内网地址保存被拒
    bad = client.patch("/api/user/settings", headers=user["headers"], json={"webhook_url": "https://127.0.0.1/hook"})
    assert bad.status_code == 400

    # 保存合法地址：回显必须脱敏，绝不暴露原文
    ok = client.patch("/api/user/settings", headers=user["headers"], json={"webhook_url": secret_hook})
    assert ok.status_code == 200, ok.text
    s = ok.json()["settings"]
    assert s["webhook_url_set"] is True
    assert "my-secret" not in json.dumps(s)
    assert "open.feishu.cn" in s["webhook_url_hint"]

    # test-webhook 接口：拦截 SSRF + 正常 200 成功 + 302 拒绝重定向
    assert client.post("/api/user/settings/test-webhook", headers=user["headers"],
                       json={"webhook_url": "https://169.254.169.254/a"}).status_code == 400

    sent = []

    class FakeClient:
        def __init__(self, status=200):
            self.status = status

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None):
            sent.append((url, json))
            return httpx.Response(self.status, request=httpx.Request("POST", url))

    monkeypatch.setattr(webhook.httpx, "AsyncClient", lambda **kw: FakeClient(200))
    res = client.post("/api/user/settings/test-webhook", headers=user["headers"], json={"webhook_url": ""})
    assert res.status_code == 200 and res.json()["ok"] is True and res.json()["platform"] == "飞书机器人"
    assert sent and sent[0][0] == secret_hook

    monkeypatch.setattr(webhook.httpx, "AsyncClient", lambda **kw: FakeClient(302))
    res302 = client.post("/api/user/settings/test-webhook", headers=user["headers"], json={"webhook_url": secret_hook})
    assert res302.status_code == 200 and res302.json()["ok"] is False and "重定向" in res302.json()["message"]

    # 清除推送地址
    cleared = client.patch("/api/user/settings", headers=user["headers"], json={"clear_webhook": True})
    assert cleared.status_code == 200 and cleared.json()["settings"]["webhook_url_set"] is False


# ---------------- 3. DDL ↔ 资料关联、提醒附带资料与过载简报 ----------------

def test_related_files_briefing_overloads_and_reminder_webhook(user, monkeypatch):
    db = SessionLocal()
    try:
        course = Course(user_id=user["id"], name="数据结构")
        db.add(course)
        db.flush()
        doc = DocumentFile(
            user_id=user["id"], course_id=course.id,
            filename="数据结构-第5章-树与二叉树（课件）.pdf", file_type="pdf", size=1024,
            tags=json.dumps({"keywords": ["二叉树", "哈夫曼树"], "sections": ["5.3 遍历"]}, ensure_ascii=False),
            outline=json.dumps([{"title": "5.3 二叉树遍历", "page": 2}], ensure_ascii=False),
        )
        db.add(doc)
        db.flush()
        # 同一天放两条 DDL（制造单日过载冲突），并让其中一条落在 24h 内触发提醒
        day_due = datetime.now() + timedelta(hours=18)
        d1 = DDL(user_id=user["id"], course_id=course.id, title="数据结构二叉树实验报告",
                 due_at=day_due, priority="high", status="pending")
        d2 = DDL(user_id=user["id"], course_id=course.id, title="数据结构哈夫曼树课后习题",
                 due_at=day_due + timedelta(minutes=30), priority="medium", status="pending")
        db.add_all([d1, d2])
        # 给用户配上 Webhook，验证 scan_and_notify 会把关联课件一起发出去
        u = db.get(User, user["id"])
        u.settings = json.dumps({"notify_ddl": True, "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/test999"})
        db.commit()
        db.refresh(d1)

        rel = related_files_for_ddl(db, user["id"], d1)
        assert rel and rel[0]["id"] == doc.id

        brief = build_daily_briefing(db, user["id"])
        assert brief["overloads"] and brief["overloads"][0]["count"] == 2
        assert brief["overloads"][0]["severity"] == "urgent"
        assert brief["actions"] and brief["actions"][0]["related_files"][0]["id"] == doc.id
        assert "过载预警" in brief["summary_text"]
    finally:
        db.close()

    # API 检查：/api/ddl 含 related_files；/api/dashboard 含 briefing；/api/dashboard/briefing 可用
    r_ddl = client.get("/api/ddl?status=pending", headers=user["headers"])
    assert r_ddl.status_code == 200
    assert any(it.get("related_files") for it in r_ddl.json()["items"])

    r_dash = client.get("/api/dashboard", headers=user["headers"])
    assert r_dash.status_code == 200 and r_dash.json()["briefing"]["overloads"]

    r_brief = client.get("/api/dashboard/briefing", headers=user["headers"])
    assert r_brief.status_code == 200 and len(r_brief.json()["actions"]) >= 1

    # 对话规则模式触发 daily_briefing 工具并返回 briefing 卡片
    r_chat = client.post("/api/chat", headers=user["headers"], json={"message": "给我一份今日学业简报"})
    assert r_chat.status_code == 200, r_chat.text
    assert any(c.get("type") == "briefing" for c in r_chat.json()["cards"])

    # scan_and_notify：提醒正文附带关联资料，且尝试推 Webhook
    pushed = []

    async def fake_send(url, title, body):
        pushed.append((url, title, body))
        return {"ok": True, "latency_ms": 5, "platform": "飞书机器人", "message": "ok"}

    monkeypatch.setattr(reminders, "send_webhook", fake_send)

    async def _run_scan():
        db2 = SessionLocal()
        try:
            reminders.scan_and_notify(db2)
            if reminders._mail_tasks:
                await asyncio.gather(*list(reminders._mail_tasks))
        finally:
            db2.close()

    asyncio.run(_run_scan())

    db = SessionLocal()
    try:
        notes = db.query(Notification).filter_by(user_id=user["id"]).all()
        assert any("关联资料" in n.body or "相关资料" in n.body for n in notes)
        assert any("树与二叉树" in n.body for n in notes)
    finally:
        db.close()
    assert any("树与二叉树" in body for _, _, body in pushed)


# ---------------- 4. 考试 DDL ↔ 复习计划双向联动 ----------------

def test_exam_ddl_and_review_plan_bidirectional_sync(user):
    # 方向 1：记一条考试 DDL 时，同课有资料且未建计划 → 主动提议生成复习计划
    exam_dt = datetime.now() + timedelta(days=14)
    exam_day = exam_dt.strftime("%Y-%m-%d")
    db = SessionLocal()
    try:
        course = Course(user_id=user["id"], name="计算机网络")
        course2 = Course(user_id=user["id"], name="编译原理")
        db.add_all([course, course2])
        db.flush()
        db.add(DocumentFile(
            user_id=user["id"], course_id=course.id,
            filename="计算机网络-第4章-网络层.md", file_type="md", size=120,
            outline=json.dumps([{"title": "4.1 IP 协议"}, {"title": "4.2 路由算法"}], ensure_ascii=False),
        ))
        db.commit()
        cid, cid2 = course.id, course2.id

        u = db.get(User, user["id"])
        res = create_ddl(
            db, u, "计算机网络期末考试", exam_dt.replace(hour=9, minute=0, second=0, microsecond=0),
            priority="high", course_name="计算机网络",
        )
        assert "复习计划" in res["reply"]
    finally:
        db.close()

    # 方向 2a：同日已有考试 DDL 时生成复习计划 → 防重不重复建 DDL
    r1 = client.post(
        "/api/review/plan",
        headers=user["headers"],
        json={"course_id": cid, "course_name": "计算机网络", "exam_date": exam_day, "hours_per_day": 2.0, "sync_exam_ddl": True},
    )
    assert r1.status_code in (200, 201), r1.text
    # 方向 2b：新课无考试 DDL 时生成计划 → 自动同步高优考试 DDL；replace=True 时也不重复
    r2 = client.post(
        "/api/review/plan",
        headers=user["headers"],
        json={"course_id": cid2, "course_name": "编译原理", "exam_date": exam_day, "hours_per_day": 2.0, "sync_exam_ddl": True},
    )
    assert r2.status_code in (200, 201), r2.text
    r3 = client.post(
        "/api/review/plan",
        headers=user["headers"],
        json={"course_id": cid2, "course_name": "编译原理", "exam_date": exam_day, "hours_per_day": 2.5, "replace": True, "sync_exam_ddl": True},
    )
    assert r3.status_code in (200, 201), r3.text

    db = SessionLocal()
    try:
        net_ddls = [d for d in db.query(DDL).filter_by(user_id=user["id"], status="pending").all() if "计算机网络" in d.title]
        comp_ddls = [d for d in db.query(DDL).filter_by(user_id=user["id"], status="pending").all() if "编译原理" in d.title]
        assert len(net_ddls) == 1 and net_ddls[0].priority == "high"
        assert len(comp_ddls) == 1 and comp_ddls[0].priority == "high" and comp_ddls[0].source == "review"
    finally:
        db.close()


# ---------------- 5. 多格式真实演示资料 seed 验证 ----------------

def test_demo_seed_generates_real_pdf_docx_pptx_and_md(user):
    from app.config import settings

    db = SessionLocal()
    try:
        u = db.get(User, user["id"])
        asyncio.run(seed._seed_fallback_md(
            db, u, seed.DOC_MAIN, scope_prefix="demo1", data_dir=settings.data_dir,
        ))
        files = db.query(DocumentFile).filter_by(user_id=u.id).all()
        exts = {f.file_type for f in files}
        assert {"pdf", "docx", "pptx", "md"}.issubset(exts), f"实际格式：{exts}"

        pdf_doc = next(f for f in files if f.file_type == "pdf")
        assert pdf_doc.stored_path and os.path.isfile(pdf_doc.stored_path) and pdf_doc.size > 500
        pdf_chunks = db.query(Chunk).filter_by(file_id=pdf_doc.id).all()
        assert pdf_chunks and any((c.page or 0) >= 2 for c in pdf_chunks)
    finally:
        db.close()


# ---------------- 6. 多服务商模型管理（类似 ZCode：配置档 / 拉取模型 / 切换 / 视觉模型） ----------------

def test_multi_provider_lifecycle_ssrf_and_masking(user, monkeypatch):
    from app.routers import user as user_route
    from app.services.llm import user_llm_options

    # 初始态：含常用服务商预设
    r0 = client.get("/api/user/providers", headers=user["headers"])
    assert r0.status_code == 200, r0.text
    assert len(r0.json()["presets"]) >= 5 and r0.json()["active_provider_id"] == ""

    # 防 SSRF 与必填校验
    for bad_base in ("http://api.deepseek.com/v1", "https://127.0.0.1/v1", "https://169.254.169.254/v1"):
        bad = client.post("/api/user/providers", headers=user["headers"], json={
            "name": "非法", "api_base": bad_base, "api_key": "sk-test-1234567890", "models": ["m1"],
        })
        assert bad.status_code == 400

    # 保存服务商 A（DeepSeek）与服务商 B（智谱 GLM）
    secret_a = "sk-deepseek-secret-alpha999"
    secret_b = "sk-zhipu-secret-beta888"
    ra = client.post("/api/user/providers", headers=user["headers"], json={
        "name": "DeepSeek 官方",
        "api_base": "https://api.deepseek.com/v1",
        "api_key": secret_a,
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "activate": True,
    })
    assert ra.status_code == 200, ra.text
    pa_id = ra.json()["provider"]["id"]
    assert secret_a not in ra.text and ra.json()["active_provider_id"] == pa_id
    assert ra.json()["effective_model"] == "deepseek-chat"

    rb = client.post("/api/user/providers", headers=user["headers"], json={
        "name": "智谱 GLM",
        "api_base": "https://open.bigmodel.cn/api/paas/v4",
        "api_key": secret_b,
        "models": ["glm-4-flash", "glm-4.7"],
        "vision_model": "glm-4v-flash",
        "activate": True,
    })
    assert rb.status_code == 200, rb.text
    pb_id = rb.json()["provider"]["id"]
    assert secret_b not in rb.text and rb.json()["active_provider_id"] == pb_id
    assert "active_vision_model" not in rb.json()

    # 验证运行时解析指向激活的智谱配置档
    db = SessionLocal()
    try:
        u = db.get(User, user["id"])
        opts = user_llm_options(u)
        assert opts["api_key"] == secret_b and opts["api_base"] == "https://open.bigmodel.cn/api/paas/v4"
        assert opts["model"] == "glm-4-flash"
    finally:
        db.close()

    # 一键切换至 DeepSeek 的第二个模型 deepseek-reasoner
    act = client.post("/api/user/providers/activate", headers=user["headers"], json={
        "provider_id": pa_id, "model": "deepseek-reasoner",
    })
    assert act.status_code == 200, act.text
    assert act.json()["active_provider_id"] == pa_id and act.json()["effective_model"] == "deepseek-reasoner"

    # 自动拉取 /models（拦截 SSRF + mock 返回标准列表）
    assert client.post("/api/user/providers/fetch-models", headers=user["headers"], json={
        "api_base": "https://127.0.0.1/v1", "api_key": "sk-12345678",
    }).status_code == 400

    class FakeModelsClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, headers=None):
            assert url == "https://api.deepseek.com/v1/models"
            assert headers and headers["Authorization"] == f"Bearer {secret_a}"
            return httpx.Response(
                200,
                json={"data": [{"id": "deepseek-reasoner"}, {"id": "deepseek-chat"}]},
                request=httpx.Request("GET", url),
            )

    monkeypatch.setattr(user_route.httpx, "AsyncClient", lambda **kw: FakeModelsClient())
    fm = client.post("/api/user/providers/fetch-models", headers=user["headers"], json={"provider_id": pa_id})
    assert fm.status_code == 200 and fm.json()["ok"] is True
    assert fm.json()["models"] == ["deepseek-chat", "deepseek-reasoner"]

    # 编辑配置档时留空 api_key 保持原密钥不丢失
    upd = client.post("/api/user/providers", headers=user["headers"], json={
        "id": pa_id, "name": "DeepSeek 改名", "api_base": "https://api.deepseek.com/v1",
        "api_key": "", "models": ["deepseek-chat", "deepseek-reasoner"], "activate": True,
    })
    assert upd.status_code == 200 and upd.json()["provider"]["api_key_set"] is True
    assert secret_a not in upd.text

    # 删除当前激活的配置档 → 自动切回系统默认
    dres = client.delete(f"/api/user/providers/{pa_id}", headers=user["headers"])
    assert dres.status_code == 200 and dres.json()["active_provider_id"] == ""
    assert len(dres.json()["providers"]) == 1

