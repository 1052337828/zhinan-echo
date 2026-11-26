"""知南·Echo 后端主入口。

lifespan 中完成：建表 / 迁移 → 种子数据 → 启动主动提醒后台循环。
中间件负责：请求 id、安全响应头、HTML 禁缓存、访问日志。
"""
import asyncio
import contextlib
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from logging.handlers import TimedRotatingFileHandler

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from starlette.datastructures import MutableHeaders

from .config import settings
from .database import SessionLocal, engine, init_db
from .agent.checkpoint import close_checkpointer
from .routers import auth, calendar, chat, ddl, export, files, misc, review, tickets, user
from .models import User
from .security import get_jwt_secret, jwt_secret_is_custom
from .services.reminders import reminder_loop
from .services.seed import seed_if_empty

APP_VERSION = "1.0.0"                 # 与 frontend/package.json 的 version 保持一致
_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
logger = logging.getLogger("zhinan.main")
access_logger = logging.getLogger("zhinan.access")

# 后端自己吐出的 HTML 页面（打包后的前端）用的内容安全策略。
# 要放宽某个来源（比如以后接了别的 CDN、字体、地图服务），只改这一个常量。
#   style-src 带 'unsafe-inline'：Vue 组件和 Element Plus 会往页面里写内联样式。
SPA_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
    "font-src 'self' data:; connect-src 'self'; frame-src 'self' blob:; worker-src 'self' blob:; "
    "object-src 'none'; base-uri 'self'"
)
# 每个响应都带的安全头
BASE_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}
_DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173",     # Vite 开发服务器
                "http://localhost:8000", "http://127.0.0.1:8000"]     # 直接访问后端


def _log_file_path() -> str:
    return os.path.join(settings.log_dir or os.path.join(settings.data_dir, "logs"), "app.log")


def _setup_logging() -> None:
    """控制台 + 按天切分的文件日志（保留 log_backup_days 天）。文件写不进去时退回只输出到控制台，不影响启动。"""
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    try:
        os.makedirs(os.path.dirname(_log_file_path()), exist_ok=True)
        handlers.append(TimedRotatingFileHandler(_log_file_path(), when="midnight",
                                                 backupCount=settings.log_backup_days, encoding="utf-8"))
    except OSError as exc:
        logger.warning("日志文件不可用，只输出到控制台：%s", exc)
    logging.basicConfig(level=settings.log_level.upper(), format=_LOG_FORMAT, handlers=handlers)
    # 访问日志统一由 RequestContextMiddleware 记录（已脱敏）。uvicorn 自带的访问日志会带上完整查询串，
    # 里面的 token / 票据不该进日志，所以关掉它
    logging.getLogger("uvicorn.access").disabled = True


_setup_logging()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.ensure_dirs()
    init_db()
    db = SessionLocal()
    try:
        await seed_if_empty(db, settings.data_dir)
        demo_ready = db.query(User).filter_by(username="demo1").first() is not None
    finally:
        db.close()
    get_jwt_secret()          # 预热：自动生成的密钥在启动时就落盘，关于密钥的提醒也出现在启动日志里
    reminder_task = asyncio.create_task(reminder_loop(SessionLocal))
    logger.info("启动完成：环境=%s 模型=%s 向量=%s 演示账号=%s JWT密钥=%s 注册=%s",
                settings.environment,
                "已启用" if settings.llm_enabled else "规则降级模式",
                "API" if settings.embedding_enabled else "本地哈希",
                "已就绪" if demo_ready else "未创建",
                "自定义" if jwt_secret_is_custom() else "自动生成",
                "开放" if settings.allow_register else "关闭")
    try:
        yield
    finally:
        reminder_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reminder_task
        await close_checkpointer()      # checkpoint 存储有一个后台线程，不关会让进程退出时挂住


_is_production = settings.environment.strip().lower() == "production"
# 生产环境不暴露接口文档
app = FastAPI(title=f"{settings.app_name} · {settings.app_desc}", lifespan=lifespan,
              docs_url=None if _is_production else "/docs",
              redoc_url=None if _is_production else "/redoc",
              openapi_url=None if _is_production else "/openapi.json")


def safe_log_path(path: str) -> str:
    """访问日志里的路径：不带查询串；日历订阅链接的路径本身就是凭据，要打码。
    顺手去掉控制字符并截断，免得有人用畸形路径往日志里塞换行伪造记录。"""
    if path.startswith("/api/calendar/"):
        return "/api/calendar/<redacted>.ics"
    return re.sub(r"[\x00-\x20\x7f]", "?", path)[:200]


class RequestContextMiddleware:
    """纯 ASGI 中间件：请求 id、安全响应头、HTML 禁缓存，外加每个 /api/ 请求一行访问日志。

    不用 BaseHTTPMiddleware：它会把响应体再包一层，流式接口（SSE）容易被它拖慢或截断。
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = secrets.token_hex(4)                      # 8 位十六进制
        scope.setdefault("state", {})["request_id"] = request_id
        path = scope.get("path", "")
        method = scope.get("method", "-")
        is_api = path.startswith("/api/")
        status = 499                   # 请求没等到响应就结束了（客户端断开）：沿用 nginx 的记法
        started = time.perf_counter()

        async def send_wrapper(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                for name, value in BASE_SECURITY_HEADERS.items():
                    headers[name] = value
                headers["X-Request-ID"] = request_id
                is_html = "text/html" in headers.get("content-type", "")
                # 后端自己吐出的 HTML 页面加 CSP（/api/ 下的 HTML 是导出页、带自己的内联脚本，不在此列）
                if is_html and not is_api:
                    headers["Content-Security-Policy"] = SPA_CONTENT_SECURITY_POLICY
                # 对 HTML 响应（SPA 页面）禁用缓存，确保浏览器始终拿到最新的 index.html；带 hash 的静态资源可以正常缓存
                if is_html or (not path.startswith("/api") and not path.startswith("/assets")
                               and "." not in path.split("/")[-1]):
                    headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            status = 500
            raise
        finally:
            if is_api:
                line = (f"method={method} path={safe_log_path(path)} status={status} "
                        f"ms={int((time.perf_counter() - started) * 1000)} rid={request_id}")
                # 健康检查探活很频繁，只记到 DEBUG，免得刷屏
                (access_logger.debug if path == "/api/health" else access_logger.info)("ACCESS %s", line)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """业务代码没处理的异常：记下完整堆栈（带请求 id，方便对上访问日志），给用户一句不泄露细节的话。"""
    rid = getattr(request.state, "request_id", "-")
    logger.exception("未处理异常 method=%s path=%s rid=%s",
                     request.method, safe_log_path(request.url.path), rid)
    return JSONResponse({"detail": "服务器开了小差，请稍后再试"}, status_code=500,
                        headers={**BASE_SECURITY_HEADERS, "X-Request-ID": rid})


def _cors_config() -> tuple[list[str], bool]:
    """(允许的来源, 是否允许带凭据)。同源请求本来就不受 CORS 限制，这里管的是跨域开发 / 联调的前端地址。
    `*` 表示全部放行——但浏览器不允许 `*` 和携带凭据同时出现，所以这种情况下凭据关闭。"""
    if settings.desktop_mode:
        return [], False
    origins = [o.strip().rstrip("/") for o in settings.cors_origins.split(",") if o.strip()]
    if "*" in origins:
        return ["*"], False
    return origins or list(_DEV_ORIGINS), True


app.add_middleware(RequestContextMiddleware)

_cors_origins, _cors_credentials = _cors_config()
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_cors_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)

_trusted_hosts = [h.strip() for h in settings.trusted_hosts.split(",") if h.strip()]
if _trusted_hosts:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=_trusted_hosts)

for router in (auth.router, chat.router, files.router, ddl.router, review.router, export.router,
               calendar.router, tickets.router, misc.router, user.router):
    app.include_router(router)


@app.get("/api/status")
def status():
    return {"app": settings.app_name, "status": "running",
            "llm": settings.llm_enabled, "embedding": settings.embedding_enabled}


_STARTED_AT = time.monotonic()


@app.get("/api/health")
def health():
    """存活 + 就绪探针。数据库连不上时返回 503，方便 nginx / 监控发现异常。"""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        db_status = "ok"
    except Exception as exc:  # noqa: BLE001 — 探针自己绝不能 500
        db_status = "error"
        logger.error("健康检查：数据库不可用（%s）", type(exc).__name__)
    return JSONResponse(
        {"ok": db_status == "ok", "db": db_status, "version": APP_VERSION,
         "uptime_seconds": int(time.monotonic() - _STARTED_AT),
         "llm": settings.llm_enabled, "embedding": settings.embedding_enabled},
        status_code=200 if db_status == "ok" else 503)


# 生产模式：若前端已构建（frontend/dist 存在）则由后端直接托管静态资源
# 兼容两种布局：服务器 /opt/echo/app + /opt/echo/frontend/dist；本地 backend/app + ../frontend/dist
_here = os.path.dirname(os.path.abspath(__file__))          # .../app
_parent = os.path.dirname(_here)                            # /opt/echo 或 .../backend
for _dist in (os.path.join(_parent, "frontend", "dist"),
              os.path.join(os.path.dirname(_parent), "frontend", "dist")):
    if os.path.isdir(_dist):
        app.mount("/", StaticFiles(directory=_dist, html=True), name="spa")
        break
