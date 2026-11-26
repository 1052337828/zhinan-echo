"""Run the desktop backend using the owning application's local data directory."""
import argparse
import asyncio
import os
import socket
import sys
import threading
from pathlib import Path


READY_PREFIX = "ECHO_READY "


def bind_loopback(preferred_port: int) -> socket.socket:
    for port in (preferred_port, 0) if preferred_port else (0,):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform == "win32":
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", port))
            return listener
        except OSError:
            listener.close()
            if port == 0:
                raise
    raise RuntimeError("无法绑定本地服务端口")


def configure(data: Path) -> None:
    data.mkdir(parents=True, exist_ok=True)
    # Settings, SQLite and the log handlers are initialised at import time.
    os.chdir(data)
    os.environ.update(
        DESKTOP_MODE="true", ENVIRONMENT="production", DATA_DIR=str(data),
        DATABASE_URL=f"sqlite:///{(data / 'zhinan.db').as_posix()}",
        LOG_DIR=str(data / "logs"), TRUSTED_HOSTS="127.0.0.1", CORS_ORIGINS="",
        JWT_SECRET="", LLM_API_KEY="", EMBEDDING_API_KEY="", VISION_API_KEY="",
        VISION_MODEL="", SMTP_PASSWORD="", SMTP_HOST="", IMPORT_DIRS="",
        SEED_DEMO="true", ALLOW_REGISTER="true",
        ZHINAN_MATERIALS_DIR=str(data / "seed_files"),
    )


async def serve(listener: socket.socket) -> int:
    import uvicorn
    from app.main import app

    config = uvicorn.Config(
        app, host="127.0.0.1", port=listener.getsockname()[1],
        loop="asyncio", http="h11", ws="none", lifespan="on",
        proxy_headers=False, access_log=False, timeout_graceful_shutdown=5,
    )
    server = uvicorn.Server(config)
    loop = asyncio.get_running_loop()

    def watch_parent() -> None:
        # Closing stdin also stops the child if the window process crashes.
        try:
            sys.stdin.buffer.readline()
        except OSError:
            pass
        if not loop.is_closed():
            loop.call_soon_threadsafe(setattr, server, "should_exit", True)

    threading.Thread(target=watch_parent, name="desktop-parent", daemon=True).start()
    task = asyncio.create_task(server.serve(sockets=[listener]))
    while not server.started and not task.done():
        await asyncio.wait({task}, timeout=0.05)
    if server.started:
        print(f"{READY_PREFIX}{listener.getsockname()[1]}", flush=True)
    await task
    return 0 if server.started else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--preferred-port", type=int, default=0)
    args = parser.parse_args()
    if not 0 <= args.preferred_port <= 65535:
        parser.error("端口应在 0 至 65535 之间")
    configure(args.data_dir.resolve())
    with bind_loopback(args.preferred_port) as listener:
        return asyncio.run(serve(listener))


if __name__ == "__main__":
    raise SystemExit(main())
