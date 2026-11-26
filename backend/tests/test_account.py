"""账号与安全相关的接口测试：注册 / 登录 / 限流、模型配置的校验与脱敏、连接测试、清空对话、注销账号，
以及导入白名单、演示数据刷新、数据库自动补列。

运行：cd backend && python -m pytest tests -q
"""
import os
import sqlite3
import uuid
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.database import SessionLocal, init_db
from app.main import app
from app.models import ChatMessage, ChatSession, Course, DDL, DocumentFile, User
from app.services.imports import resolve_importable_path

client = TestClient(app)
PASSWORD = "echo123456"
init_db()            # 这个模块可能被单独运行：先建表


def _ip():
    tag = uuid.uuid4().int
    return {"X-Forwarded-For": f"10.{tag % 250 + 1}.{tag // 250 % 250 + 1}.{tag // 62500 % 250 + 1}"}


def _signup(name=None, password=PASSWORD, headers=None):
    name = name or f"acc_{uuid.uuid4().hex[:10]}"
    r = client.post("/api/auth/register", json={"username": name, "password": password}, headers=headers or _ip())
    assert r.status_code == 200, r.text
    return name, password, {"Authorization": f"Bearer {r.json()['token']}"}


# ---------------- 注册 / 登录 / 限流 ----------------

def test_register_rejects_weak_or_malformed_input():
    h = _ip()
    for body in ({"username": "ab", "password": PASSWORD},                       # 太短？用户名 2–32 位，这个是合法下限，单独在下面验证
                 {"username": "x", "password": PASSWORD},
                 {"username": "bad name!", "password": PASSWORD},
                 {"username": "short_pw_" + uuid.uuid4().hex[:6], "password": "1234567"},
                 {"username": "long_pw_" + uuid.uuid4().hex[:6], "password": "x" * 65}):
        r = client.post("/api/auth/register", json=body, headers=h)
        if body["username"] == "ab":                                        # 两位用户名是合法下限
            assert r.status_code == 200, (body, r.text[:120])
        else:                                                               # 其余都被参数校验（422）或接口（400）拒绝
            assert r.status_code in (400, 422), (body, r.status_code, r.text[:120])


def test_wrong_password_is_a_plain_401_with_a_generic_message():
    name, password, _ = _signup()
    h = _ip()
    r = client.post("/api/auth/login", json={"username": name, "password": "definitely-wrong"}, headers=h)
    assert r.status_code == 401 and "用户名或密码" in r.json()["detail"]
    unknown = client.post("/api/auth/login", json={"username": name + "_nope", "password": "definitely-wrong"}, headers=h)
    assert unknown.status_code == 401 and unknown.json()["detail"] == r.json()["detail"]      # 不透露用户是否存在


def test_login_is_rate_limited_per_source():
    name, password, _ = _signup()
    h = _ip()
    limited = None
    for _ in range(settings.login_rate_limit_per_minute + 3):
        r = client.post("/api/auth/login", json={"username": name, "password": "wrong"}, headers=h)
        if r.status_code == 429:
            limited = r
            break
    assert limited is not None, "连续输错密码没有被限流"
    assert "retry-after" in limited.headers
    # 换一个来源不受影响
    ok = client.post("/api/auth/login", json={"username": name, "password": password}, headers=_ip())
    assert ok.status_code == 200


def test_token_in_query_string_is_no_longer_accepted():
    name, password, h = _signup()
    token = h["Authorization"][7:]
    assert client.get("/api/auth/me", params={"token": token}).status_code == 401
    assert client.get("/api/auth/me", headers=h).status_code == 200


# ---------------- 模型配置 ----------------

def test_llm_settings_are_validated_and_never_echoed(monkeypatch):
    _, _, h = _signup()
    custom = "https://llm.example.com/v1"
    # 自定义接口地址但没带自己的 Key：拒绝（否则服务器的 Key 会被发到别人填的地址）
    r = client.patch("/api/user/settings", json={"llm_api_base": custom}, headers=h)
    assert r.status_code == 400, r.text
    for bad in ("http://llm.example.com/v1", "https://127.0.0.1:8000/v1", "https://localhost/v1",
                "https://192.168.1.10/v1", "https://169.254.169.254/latest", "ftp://x.example.com", "not a url"):
        r = client.patch("/api/user/settings", json={"llm_api_base": bad, "llm_api_key": "sk-user-own-key-123"}, headers=h)
        assert r.status_code == 400, bad

    secret = "sk-user-own-key-" + uuid.uuid4().hex
    r = client.patch("/api/user/settings", json={"llm_api_base": custom, "llm_api_key": secret,
                                                 "llm_model": "some-model"}, headers=h)
    assert r.status_code == 200, r.text
    for view in (r.json()["settings"], client.get("/api/user/settings", headers=h).json()):
        assert secret not in str(view), "接口把用户的 Key 原样返回给了浏览器"
        assert view["llm_api_key_set"] is True and view["llm_model"] == "some-model"
    # 留空 = 保持不变
    r = client.patch("/api/user/settings", json={"llm_api_key": "", "theme": "light"}, headers=h)
    assert r.status_code == 200 and r.json()["settings"]["llm_api_key_set"] is True
    # 用系统 Key 的请求，只会发往系统配置的地址：get_chat_model 不采用用户填的地址
    from app.services.llm import _resolve
    _, base, _ = _resolve(None, None, custom)
    assert base == settings.llm_api_base
    # 只清 Key、却留着自定义地址：拒绝（那等于让系统的 Key 发往自定义地址）
    r = client.patch("/api/user/settings", json={"clear_llm_key": True}, headers=h)
    assert r.status_code == 400
    # 清除 Key 并把地址恢复为默认：之后用系统配置
    r = client.patch("/api/user/settings", json={"clear_llm_key": True, "llm_api_base": ""}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["llm_api_key_set"] is False


def test_llm_connection_test_reports_outcome(monkeypatch):
    import app.routers.user as user_route

    async def fake_probe(base, key, model):
        return {"ok": True, "latency_ms": 123, "model": model, "message": "连接成功"}

    monkeypatch.setattr(user_route, "_probe_llm", fake_probe)
    _, _, h = _signup()
    r = client.post("/api/user/settings/test-llm",
                    json={"llm_api_base": "https://llm.example.com/v1", "llm_api_key": "sk-user-own-key-123",
                          "llm_model": "m1"}, headers=h)
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["latency_ms"] == 123

    async def failing(base, key, model):
        return {"ok": False, "latency_ms": 0, "model": model, "message": "接口拒绝了请求：API Key 不正确"}

    monkeypatch.setattr(user_route, "_probe_llm", failing)
    r = client.post("/api/user/settings/test-llm", json={}, headers=h)
    assert r.status_code == 200 and r.json()["ok"] is False and "Key" in r.json()["message"]


# ---------------- 数据由用户自己做主 ----------------

def _seed_owned(user_id):
    db = SessionLocal()
    course = Course(user_id=user_id, name="我的课程")
    db.add(course); db.flush()
    db.add(DDL(user_id=user_id, title="我的任务", due_at=datetime.now() + timedelta(days=2), course_id=course.id))
    session = ChatSession(user_id=user_id, title="对话")
    db.add(session); db.flush()
    db.add(ChatMessage(session_id=session.id, user_id=user_id, role="user", content="你好"))
    db.commit()
    ids = (course.id, session.id)
    db.close()
    return ids


def test_clear_chat_history_removes_only_conversations():
    _, _, h = _signup()
    me = client.get("/api/auth/me", headers=h).json()
    course_id, session_id = _seed_owned(me["id"])
    r = client.post("/api/chat", json={"message": "下周有哪些DDL？"}, headers=h)       # 走规则模式，产生一段真实对话
    assert r.status_code == 200
    assert client.get("/api/chat/sessions", headers=h).json()
    assert client.delete("/api/user/chat-history", headers=h).json()["ok"] is True
    assert client.get("/api/chat/sessions", headers=h).json() == []
    db = SessionLocal()
    try:
        assert db.query(Course).filter_by(user_id=me["id"]).count() == 1                 # DDL、课程不受影响
        assert db.query(ChatMessage).filter_by(user_id=me["id"]).count() == 0
    finally:
        db.close()


def test_delete_account_needs_password_and_removes_everything():
    name, password, h = _signup()
    me = client.get("/api/auth/me", headers=h).json()
    uid = me["id"]
    _seed_owned(uid)
    db = SessionLocal()
    uploads = os.path.join(settings.data_dir, "uploads", str(uid))
    os.makedirs(uploads, exist_ok=True)
    with open(os.path.join(uploads, "x.txt"), "w") as f:
        f.write("hi")
    f = DocumentFile(user_id=uid, filename="x.txt", file_type="txt", size=2, stored_path=os.path.join(uploads, "x.txt"))
    db.add(f); db.commit(); db.close()

    assert client.request("DELETE", "/api/user/account", json={"password": "wrong"}, headers=h).status_code == 400
    assert client.request("DELETE", "/api/user/account", json={"password": password}, headers=h).json()["ok"] is True
    assert client.get("/api/auth/me", headers=h).status_code == 401                       # 令牌随之失效
    db = SessionLocal()
    try:
        assert db.get(User, uid) is None
        for model in (Course, DDL, ChatSession, ChatMessage, DocumentFile):
            assert db.query(model).filter_by(user_id=uid).count() == 0, model.__name__
    finally:
        db.close()
    assert not os.path.exists(os.path.join(uploads, "x.txt")), "注销后上传的文件还留在磁盘上"


# ---------------- 导入白名单 / 演示数据 / 数据库升级 ----------------

def test_import_allowlist_rejects_everything_else_with_one_message(tmp_path):
    from app.services.imports import GENERIC_DENIAL
    outside = tmp_path / "私人笔记.md"
    outside.write_text("# 私人", encoding="utf-8")
    missing = tmp_path / "根本不存在.md"
    for raw in (str(outside), str(missing), "relative/path.md", "~/secret.md", str(tmp_path / ".." / "etc" / "passwd")):
        path, why = resolve_importable_path(raw)
        assert path is None and why == GENERIC_DENIAL, raw            # 一视同仁：不暴露文件是否存在
    allowed = tmp_path / "imports"
    allowed.mkdir()
    good = allowed / "笔记.md"
    good.write_text("# 可以导入", encoding="utf-8")
    monkey_root = tmp_path
    import app.services.imports as imports
    saved = imports.allowed_import_roots
    imports.allowed_import_roots = lambda: [allowed.resolve()]
    try:
        assert resolve_importable_path(str(good))[0] == good.resolve()
        link = allowed / "link.md"
        os.symlink(outside, link)
        assert resolve_importable_path(str(link))[0] is None            # 目录里指向外部的软链接也不行
    finally:
        imports.allowed_import_roots = saved
        assert monkey_root is not None


def test_demo_ddls_are_refreshed_to_the_future_and_idempotent():
    from app.services.seed import DEMO_DDL_SAMPLES, SEED_DDL_SOURCE, refresh_demo_ddls
    db = SessionLocal()
    try:
        demo = db.query(User).filter_by(username="demo1").first()
        if demo is None:
            demo = User(username="demo1", password_hash="x", nickname="demo1")
            db.add(demo); db.commit()
        uid = demo.id
        db.query(DDL).filter_by(user_id=uid).delete(synchronize_session=False)
        db.add(DDL(user_id=uid, title="很久以前的演示任务", due_at=datetime.now() - timedelta(days=300),
                   status="pending", source=SEED_DDL_SOURCE))
        db.add(DDL(user_id=uid, title="用户自己记的任务", due_at=datetime.now() - timedelta(days=300),
                   status="pending", source="chat"))
        db.commit()
        first = refresh_demo_ddls(db)
        second = refresh_demo_ddls(db)
        rows = db.query(DDL).filter_by(user_id=uid).all()
        seeds = [d for d in rows if d.source == SEED_DDL_SOURCE]
        assert len(seeds) == len(DEMO_DDL_SAMPLES["demo1"]) == first == second
        assert all(d.due_at > datetime.now() for d in seeds), "演示任务里有已经过期的"
        assert any(d.title == "用户自己记的任务" for d in rows), "刷新演示数据时动了用户自己的任务"
        assert not any(d.title == "很久以前的演示任务" for d in rows)
    finally:
        db.close()


def test_migration_adds_missing_columns_to_an_old_database(tmp_path):
    """老版本升级：模型里新增的列，在旧数据库上自动补齐（只加不删）。"""
    old = tmp_path / "old.db"
    con = sqlite3.connect(old)
    con.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT, email TEXT, "
                "nickname TEXT, created_at TIMESTAMP)")
    con.execute("INSERT INTO users (id, username, password_hash) VALUES (1, 'old_user', 'pbkdf2$x$y')")
    con.commit(); con.close()
    from app.database import _migrate_add_columns
    from sqlalchemy import create_engine
    engine = create_engine(f"sqlite:///{old}")
    try:
        added = _migrate_add_columns(engine)
        con = sqlite3.connect(old)
        cols = {r[1] for r in con.execute("PRAGMA table_info(users)")}
        row = con.execute("SELECT id, username, avatar, settings FROM users").fetchone()
        con.close()
        assert added >= 2 and {"avatar", "settings"} <= cols, cols
        assert row[0] == 1 and row[1] == "old_user" and row[2] == "" and row[3] == "{}"   # 旧数据原样保留
    finally:
        engine.dispose()
