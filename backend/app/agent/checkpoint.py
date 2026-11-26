"""会话状态的持久化（LangGraph checkpointer）。

LLM 模式下，每一轮对话的消息流按会话保存，下一轮由框架自动接上——多轮记忆不再靠「取最近 8 条」；
向用户提问后的「暂停 / 恢复」也依赖它。

注意：这里必须用 AsyncSqliteSaver（本版本的同步 SqliteSaver 不支持异步调用），它绑定创建它的
event loop，所以按 loop 缓存；它后台有一个线程，进程退出前要 close_checkpointer()，否则会被挂住。
"""
import asyncio
import logging
import os

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from ..config import settings

logger = logging.getLogger("zhinan.checkpoint")
_held: dict = {"loop": None, "saver": None}


def get_checkpointer():
    """返回进程级单例。必须在 event loop 里调用（异步接口）。"""
    loop = asyncio.get_running_loop()
    if _held["saver"] is None or _held["loop"] is not loop:
        os.makedirs(settings.data_dir, exist_ok=True)
        _held["saver"] = AsyncSqliteSaver(aiosqlite.connect(os.path.join(settings.data_dir, "checkpoints.db")))
        _held["loop"] = loop
    return _held["saver"]


def checkpoint_path() -> str:
    return os.path.join(settings.data_dir, "checkpoints.db")


def _delete_threads_sync(prefix: str) -> int:
    """删除编号以 prefix 开头的会话线（sqlite3 的同步操作，放在线程里跑）。"""
    path = checkpoint_path()
    if not os.path.exists(path):
        return 0
    import sqlite3
    removed = 0
    con = sqlite3.connect(path, timeout=10)
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        pattern = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        for table in tables:
            if "thread_id" not in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}:
                continue
            removed += con.execute(f"DELETE FROM {table} WHERE thread_id LIKE ? ESCAPE '\\'",
                                   (pattern,)).rowcount
        con.commit()
    except sqlite3.Error:
        logger.warning("删除会话状态失败", exc_info=True)
    finally:
        con.close()
    return removed


async def delete_threads(prefix: str) -> int:
    """用户删除一段对话或注销账号时，把对应的会话记忆一并删掉。"""
    return await asyncio.to_thread(_delete_threads_sync, prefix)


async def close_checkpointer() -> None:
    """关闭后台连接线程。"""
    saver, _held["saver"], _held["loop"] = _held["saver"], None, None
    if saver is not None:
        try:
            await saver.conn.close()
        except Exception:  # noqa: BLE001
            logger.debug("关闭 checkpoint 连接失败", exc_info=True)
