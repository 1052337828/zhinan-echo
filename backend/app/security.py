"""认证：PBKDF2 密码哈希 + 手写紧凑 JWT（无第三方依赖）+ 签名密钥的解析。"""
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from datetime import datetime

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .config import settings
from .database import get_db
from .models import User

logger = logging.getLogger("zhinan.security")

_B64 = "utf-8"

# OWASP 对 PBKDF2-HMAC-SHA256 的建议迭代次数。次数写进哈希串，以后调高不影响旧哈希的校验
PBKDF2_ITERATIONS = 600_000
_LEGACY_ITERATIONS = 120_000          # 第一版哈希的迭代次数（旧格式里没有记录，只能写死）

# 运营者没有配置密钥时，代码里出现过的几个「占位密钥」。它们随源码公开，等于没有密钥
_INSECURE_SECRETS = {"zhinan-echo-dev-secret-change-me", "change-me-in-production",
                     "please-change-me-in-production"}
_MIN_SECRET_LEN = 32

_jwt_secret_lock = threading.Lock()
_jwt_secret_cache: str | None = None     # 自动生成的密钥只在进程内读一次，保证运行期间稳定


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode(_B64)


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


# ----------------------------- 密码 -----------------------------
def hash_password(password: str) -> str:
    """新哈希格式：pbkdf2_sha256$<迭代次数>$<盐>$<派生密钥>（后两段为 base64url）。"""
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${_b64url(salt)}${_b64url(dk)}"


def verify_password(password: str, stored: str) -> bool:
    """同时认两种格式：新的 pbkdf2_sha256$次数$盐$密钥，和旧的 pbkdf2$盐$密钥（12 万次）。"""
    try:
        parts = (stored or "").split("$")
        if parts[0] == "pbkdf2_sha256" and len(parts) == 4:
            iterations = int(parts[1])
            salt_s, dk_s = parts[2], parts[3]
        elif parts[0] == "pbkdf2" and len(parts) == 3:
            iterations, (salt_s, dk_s) = _LEGACY_ITERATIONS, (parts[1], parts[2])
        else:
            return False
        salt = _b64url_decode(salt_s)
        expected = _b64url_decode(dk_s)
    except (ValueError, TypeError):        # 格式不对 / base64 不合法（binascii.Error 是 ValueError 的子类）
        return False
    got = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return hmac.compare_digest(got, expected)


def needs_rehash(stored: str) -> bool:
    """旧格式的哈希：登录成功后顺手换成新格式（迭代次数更高）。"""
    return not (stored or "").startswith("pbkdf2_sha256$")


_DUMMY_SALT = b"zhinan-echo-timing-equaliser"


def burn_password_check(password: str) -> None:
    """用户不存在时调用：做一次和「校验密码」等量的 PBKDF2。两种失败的响应耗时一致，
    就没法通过计时来判断某个用户名是否已注册。"""
    hashlib.pbkdf2_hmac("sha256", password.encode(), _DUMMY_SALT, PBKDF2_ITERATIONS)


# ----------------------------- JWT 密钥 -----------------------------
def _secret_path() -> str:
    return os.path.join(settings.data_dir, ".jwt_secret")


def secret_is_insecure(secret: str) -> bool:
    """空的、太短的（不足 32 个字符）、或者仍是代码 / 示例里的占位值，都视为不安全。"""
    s = (secret or "").strip()
    return len(s) < _MIN_SECRET_LEN or s.lower() in _INSECURE_SECRETS


def _read_file_secret(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            value = f.read().strip()
    except OSError:
        return ""
    return value if len(value) >= _MIN_SECRET_LEN else ""


def _generate_file_secret(path: str) -> str:
    """读取数据目录里的随机密钥；没有就生成一个写进去（权限 0600，只有运行账号可读）。"""
    value = _read_file_secret(path)
    if value:
        return value
    os.makedirs(os.path.dirname(path), exist_ok=True)
    token = secrets.token_hex(32)
    try:
        # O_EXCL：多个进程同时首次启动时，只有第一个创建文件，其余的去读它写下的值，保证大家用同一把密钥
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        value = _read_file_secret(path)
        if value:
            return value
        # 文件在但内容是空的 / 过短（没写完或被改坏）：重写一份
        fd = os.open(path, os.O_WRONLY | os.O_TRUNC)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token)
    return token


def get_jwt_secret() -> str:
    """签名用的密钥：配置了足够强的自定义密钥就用它；否则用数据目录里自动生成的随机密钥。"""
    global _jwt_secret_cache
    configured = (settings.jwt_secret or "").strip()
    if not secret_is_insecure(configured):
        return configured
    with _jwt_secret_lock:
        if _jwt_secret_cache is None:
            _jwt_secret_cache = _generate_file_secret(_secret_path())
            # 只在第一次解析时提醒一次
            logger.warning(
                "JWT_SECRET 未设置、过短或仍是示例值：已自动生成随机密钥并保存到 %s，"
                "此前签发的登录令牌全部失效（用户需要重新登录）。"
                "想用固定密钥，请在环境变量 JWT_SECRET 中设置至少 %d 个字符的随机串。", _secret_path(), _MIN_SECRET_LEN)
        return _jwt_secret_cache


def jwt_secret_is_custom() -> bool:
    """启动摘要用：密钥是运营者配置的，还是自动生成的。"""
    return not secret_is_insecure(settings.jwt_secret)


def reset_jwt_secret_cache() -> None:
    """清掉自动生成密钥的缓存（测试切换配置时用）。"""
    global _jwt_secret_cache
    with _jwt_secret_lock:
        _jwt_secret_cache = None


# ----------------------------- 令牌 -----------------------------
def create_token(user_id: int, created_at: datetime | None = None) -> str:
    """签发登录令牌。created_at 是账号的创建时间：注销后 id 可能被新注册的账号复用，
    带上它就能让「上一个同 id 账号」的旧令牌失效。"""
    now = int(time.time())
    payload = {"sub": user_id, "iat": now, "exp": now + settings.jwt_expire_hours * 3600}
    if created_at is not None:
        payload["crt"] = created_at.strftime("%Y-%m-%dT%H:%M:%S")
    return _sign(json.dumps(payload, separators=(",", ":")))


def _sign(payload_json: str) -> str:
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = _b64url(payload_json.encode())
    sig = hmac.new(get_jwt_secret().encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url(sig)}"


def _decode(token: str) -> dict | None:
    """验签并返回载荷；签名不对、过期、格式不对都返回 None。"""
    try:
        header, payload, sig = token.split(".")
        if json.loads(_b64url_decode(header)).get("alg") != "HS256":
            return None
        expect = hmac.new(get_jwt_secret().encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
        # 直接比对规范化的 base64url 签名串：避免末尾多余填充比特被静默忽略导致的签名延展
        if not hmac.compare_digest(sig, _b64url(expect)):
            return None
        data = json.loads(_b64url_decode(payload))
        if data.get("exp", 0) < time.time():
            return None
        int(data["sub"])                 # sub 必须是整数
        return data
    except Exception:  # noqa: BLE001 — 令牌来自外部，任何一步出错都只当作无效
        return None


def parse_token(token: str) -> int | None:
    """验签并返回用户 id；无效返回 None。"""
    data = _decode(token)
    return int(data["sub"]) if data else None


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    # 只认 Authorization 头。登录令牌有效期为数天，不能出现在 URL 里（会进访问日志、浏览器历史和 Referer）；
    # 预览 / 下载这类必须用 URL 的地方，走 services/tickets.py 的 10 分钟票据
    auth = request.headers.get("Authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else ""
    data = _decode(token)
    user = db.get(User, data["sub"]) if data else None
    if user is None or not _same_account(data, user):
        raise HTTPException(status_code=401, detail="未登录或登录已过期")
    return user


def _same_account(claims: dict, user: User) -> bool:
    """令牌是不是签给「现在这个」账号的（防止 id 复用后旧令牌认亲）。没有 crt 的是旧令牌，照旧放行。"""
    issued_for = claims.get("crt")
    if issued_for is None or user.created_at is None:
        return True
    return hmac.compare_digest(issued_for, user.created_at.strftime("%Y-%m-%dT%H:%M:%S"))


def now_local() -> datetime:
    return datetime.now()
