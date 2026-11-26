"""SQLAlchemy 数据库会话管理（SQLite 开发模式 / PostgreSQL 生产模式）。"""
import logging
import os

from sqlalchemy import Column, create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.schema import CreateColumn

from .config import settings

logger = logging.getLogger("zhinan.database")

url = settings.database_url
# SQLite 并发优化：busy_timeout 等待锁而非立即失败；WAL 模式允许读写并发
connect_args = {"check_same_thread": False, "timeout": 30} if url.startswith("sqlite") else {}
engine = create_engine(url, connect_args=connect_args, pool_pre_ping=True)

if url.startswith("sqlite"):
    from sqlalchemy import event

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from . import models  # noqa: F401 确保模型注册
    os.makedirs(settings.data_dir, exist_ok=True)
    _create_schema(engine)


def _create_schema(bind) -> None:
    """建缺失的表，再给已存在的表补上缺失的列。"""
    Base.metadata.create_all(bind=bind)
    _migrate_add_columns(bind)


def _fallback_default(col) -> object:
    """给老行用的初值：优先用模型里的 Python 默认值，没有就按类型给一个中性的值。"""
    py = getattr(col.default, "arg", None)
    if isinstance(py, bool):
        return "1" if py else "0"
    if isinstance(py, (str, int, float)):
        return str(py)
    type_name = type(col.type).__name__.lower()
    if "date" in type_name or "time" in type_name:
        return text("CURRENT_TIMESTAMP")
    if any(part in type_name for part in ("int", "bool", "float", "numeric")):
        return "0"
    return ""


def _add_column_sql(bind, col) -> str:
    """ALTER TABLE ... ADD COLUMN 后面那段列定义。"""
    if not col.nullable and col.server_default is None:
        # NOT NULL 的新列必须带默认值（否则 SQLite 拒绝添加），老行也不能是 NULL——模型不允许
        col = Column(col.name, col.type, nullable=False, server_default=_fallback_default(col))
    return str(CreateColumn(col).compile(dialect=bind.dialect))


def _migrate_add_columns(bind=None) -> int:
    """给已存在的表补上模型里新增的列（只加列：不删列、不改类型、不动已有的数据）。返回补了几列。

    逐个对比 app.models 里的每张表和数据库里的实际列，所以以后给模型加字段不需要再改这里。
    """
    from sqlalchemy import inspect
    bind = bind or engine
    insp = inspect(bind)
    existing_tables = set(insp.get_table_names())
    added = 0
    with bind.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue                         # 刚由 create_all 新建的表本来就是最新的
            existing_columns = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing_columns:
                    continue
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN {_add_column_sql(bind, col)}'))
                added += 1
                logger.info("数据库迁移：表 %s 补充列 %s", table.name, col.name)
    return added
