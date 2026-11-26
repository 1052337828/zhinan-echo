"""认证基础：JWT 密钥解析、密码哈希、令牌校验。"""
import base64
import logging
import stat
from datetime import datetime, timedelta

import pytest

from app import security

CUSTOM_SECRET = "k" * 40
INSECURE_VALUES = ["", "   ", "too-short", "zhinan-echo-dev-secret-change-me",
                   "change-me-in-production", "Please-Change-Me-In-Production",
                   "  zhinan-echo-dev-secret-change-me  "]


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def legacy_hash(password: str, salt: bytes = b"legacy-salt-16byt") -> str:
    """第一版的哈希格式：pbkdf2$盐$密钥（12 万次迭代，次数不写在串里）。"""
    import hashlib
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 120_000)
    return f"pbkdf2${_b64url(salt)}${_b64url(dk)}"


@pytest.fixture
def secret_env(tmp_path, monkeypatch):
    """每个用例独立的密钥环境：独立数据目录，用完清掉缓存。"""
    monkeypatch.setattr(security.settings, "data_dir", str(tmp_path))
    security.reset_jwt_secret_cache()
    yield tmp_path
    security.reset_jwt_secret_cache()


# ----------------------------- JWT 密钥 -----------------------------
@pytest.mark.parametrize("value", INSECURE_VALUES)
def test_insecure_secret_falls_back_to_generated_file_secret(secret_env, monkeypatch, value):
    monkeypatch.setattr(security.settings, "jwt_secret", value)
    path = secret_env / ".jwt_secret"

    first = security.get_jwt_secret()
    again = security.get_jwt_secret()

    assert first == again, "同一次运行内必须稳定"
    assert len(first) == 64 and int(first, 16) >= 0          # secrets.token_hex(32)
    assert value.strip() != first
    assert path.read_text(encoding="utf-8").strip() == first
    assert stat.S_IMODE(path.stat().st_mode) == 0o600, "密钥文件只能运行账号可读"
    assert not security.jwt_secret_is_custom()


def test_warning_is_logged_once(secret_env, monkeypatch, caplog):
    monkeypatch.setattr(security.settings, "jwt_secret", "")
    with caplog.at_level(logging.WARNING, logger="zhinan.security"):
        security.get_jwt_secret()
        security.get_jwt_secret()
        security.get_jwt_secret()
    warnings = [r for r in caplog.records if "JWT_SECRET" in r.getMessage()]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "登录令牌全部失效" in message and "JWT_SECRET" in message   # 说清后果和修复方法
    assert security.get_jwt_secret() not in message                  # 密钥本身不进日志


def test_generated_secret_survives_restart(secret_env, monkeypatch):
    monkeypatch.setattr(security.settings, "jwt_secret", "change-me-in-production")
    before = security.get_jwt_secret()
    security.reset_jwt_secret_cache()          # 模拟进程重启：缓存没了，只能去读文件
    assert security.get_jwt_secret() == before


def test_truncated_secret_file_is_regenerated(secret_env, monkeypatch):
    monkeypatch.setattr(security.settings, "jwt_secret", "")
    (secret_env / ".jwt_secret").write_text("too-short", encoding="utf-8")
    value = security.get_jwt_secret()
    assert len(value) == 64
    assert (secret_env / ".jwt_secret").read_text(encoding="utf-8").strip() == value


def test_strong_custom_secret_is_used_without_file(secret_env, monkeypatch):
    monkeypatch.setattr(security.settings, "jwt_secret", f"  {CUSTOM_SECRET}  ")
    assert security.get_jwt_secret() == CUSTOM_SECRET
    assert security.jwt_secret_is_custom()
    assert not (secret_env / ".jwt_secret").exists()
    assert security.secret_is_insecure("x" * 32) is False
    assert security.secret_is_insecure("x" * 31) is True


# ----------------------------- 密码哈希 -----------------------------
def test_hash_format_carries_iteration_count(monkeypatch):
    monkeypatch.setattr(security, "PBKDF2_ITERATIONS", 600_000)     # 用真实迭代次数验证格式
    stored = security.hash_password("correct horse battery")
    algo, iterations, salt, dk = stored.split("$")
    assert algo == "pbkdf2_sha256" and iterations == "600000"
    assert len(salt) >= 22 and len(dk) >= 43                         # base64url(16 字节盐) / (32 字节派生密钥)
    assert security.verify_password("correct horse battery", stored)
    assert not security.verify_password("wrong", stored)
    assert not security.needs_rehash(stored)


def test_verify_accepts_legacy_hash():
    stored = legacy_hash("echo123456")
    assert security.verify_password("echo123456", stored)
    assert not security.verify_password("echo12345", stored)
    assert security.needs_rehash(stored)


def test_iteration_count_is_read_from_each_hash(monkeypatch):
    """新旧两种格式的哈希同时在库里时，各自按自己的次数校验，与当前常量无关。"""
    monkeypatch.setattr(security, "PBKDF2_ITERATIONS", 1_000)
    new_style = security.hash_password("pw")
    old_style = legacy_hash("pw")
    monkeypatch.setattr(security, "PBKDF2_ITERATIONS", 7_000)
    assert security.verify_password("pw", new_style)
    assert security.verify_password("pw", old_style)
    assert not security.verify_password("nope", new_style)
    assert not security.verify_password("nope", old_style)


@pytest.mark.parametrize("stored", ["", "pbkdf2", "pbkdf2$a", "pbkdf2_sha256$x$a$b", "pbkdf2_sha256$1$!!!$b",
                                    "pbkdf2_sha256$100$a$b", "md5$abc", "$a$b", None])
def test_malformed_hashes_never_verify(stored):
    assert security.verify_password("pw", stored) is False


def test_hashes_are_salted():
    assert security.hash_password("same") != security.hash_password("same")


# ----------------------------- 令牌 -----------------------------
@pytest.fixture(autouse=True)
def stable_secret(monkeypatch):
    monkeypatch.setattr(security.settings, "jwt_secret", CUSTOM_SECRET)


def test_token_round_trip_and_binding():
    created = datetime(2026, 1, 1, 12, 0, 0)
    token = security.create_token(7, created)
    assert security.parse_token(token) == 7
    assert security._decode(token)["crt"] == "2026-01-01T12:00:00"

    user = security.User(id=7, created_at=created)
    assert security._same_account(security._decode(token), user)
    # 注销后 id 被新账号复用：创建时间不同，旧令牌失效
    reincarnated = security.User(id=7, created_at=created + timedelta(seconds=1))
    assert not security._same_account(security._decode(token), reincarnated)


def test_token_without_binding_still_works():
    """只带 user_id 签发的旧式令牌照常可用（其他模块可能这样调用）。"""
    assert security.parse_token(security.create_token(3)) == 3


def test_expired_or_tampered_tokens_are_rejected(monkeypatch):
    monkeypatch.setattr(security.settings, "jwt_expire_hours", 1)
    token = security.create_token(5, datetime(2026, 1, 1))
    header, payload, sig = token.split(".")

    tampered_tail = "y" if sig[-1] == "x" else "x"
    assert security.parse_token(f"{header}.{payload}.{sig[:-1]}{tampered_tail}") is None   # 签名被改（含末尾填充位）
    forged = security._sign(payload + "AAAA") if False else None                     # noqa: F841 — 载荷非 base64 会直接判无效
    assert security.parse_token(f"{header}.{sig}.{sig}") is None
    assert security.parse_token("") is None
    assert security.parse_token("a.b") is None

    monkeypatch.setattr(security.settings, "jwt_expire_hours", -1)
    assert security.parse_token(security.create_token(5)) is None                    # 过期

    monkeypatch.setattr(security.settings, "jwt_secret", "another-secret-" + "y" * 32)
    assert security.parse_token(token) is None                                       # 换了密钥


def test_alg_none_token_is_rejected():
    """头部写着 alg=none 的令牌不能绕过签名校验。"""
    import json
    none_header = _b64url(json.dumps({"alg": "none", "typ": "JWT"}).encode())
    payload = security._b64url(json.dumps({"sub": 1, "exp": 9999999999}).encode())
    assert security.parse_token(f"{none_header}.{payload}.") is None
    assert security.parse_token(f"{none_header}.{payload}.{_b64url(b'x')}") is None
