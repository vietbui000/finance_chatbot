"""Database của ứng dụng (ARCHITECTURE §4.3) qua SQLAlchemy.

- Có `PG_HOST` trong .env → PostgreSQL (database `PG_DATABASE`, tự tạo nếu chưa có).
- Không có → SQLite `data/app.db` (khi phát triển / chạy test).

Bảng định nghĩa ở core/schema.py, được tạo tự động lần đầu kết nối (`create_all`, chỉ tạo
bảng còn thiếu). Khi cần sửa bảng đã có dữ liệu, sẽ thêm Alembic.

Dùng:
    from core.db import connect
    from core.schema import users
    with connect() as conn:                       # một transaction: commit khi xong, rollback khi lỗi
        conn.execute(users.insert().values(telegram_id=123))
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import URL, Connection, Engine, create_engine, event, make_url, text

from core.config import Settings, get_settings
from core.schema import metadata

log = logging.getLogger(__name__)


def database_url(settings: Settings | None = None) -> URL:
    s = settings or get_settings()
    if s.use_postgres:
        return URL.create(
            "postgresql+psycopg",
            username=s.pg_user,
            password=s.pg_password.get_secret_value() if s.pg_password else None,  # URL tự mã hoá @ ! ...
            host=s.pg_host,
            port=s.pg_port,
            database=s.pg_database,
            query={"sslmode": s.pg_sslmode, "connect_timeout": "10", "application_name": "finance_bot"},
        )
    s.db_path.parent.mkdir(parents=True, exist_ok=True)
    return URL.create("sqlite+pysqlite", database=str(s.db_path))


def ensure_database(url: URL) -> bool:
    """PostgreSQL: tạo database nếu chưa có (kết nối qua database `postgres`). True nếu vừa tạo."""
    if url.get_backend_name() != "postgresql":
        return False
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": url.database}).scalar()
            if exists:
                return False
            name = conn.dialect.identifier_preparer.quote(url.database)
            conn.execute(text(f"CREATE DATABASE {name}"))
            log.info("Đã tạo database %s", url.database)
            return True
    finally:
        admin.dispose()


def make_engine(url: URL | str) -> Engine:
    """Tạo engine, cấu hình theo loại database và tạo bảng còn thiếu."""
    url = make_url(url)
    if url.get_backend_name() == "sqlite":
        engine = create_engine(url, connect_args={"timeout": 30})

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):  # SQLite mặc định tắt khoá ngoại
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()
    else:
        ensure_database(url)
        engine = create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5, pool_recycle=1800)
    metadata.create_all(engine)
    return engine


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    return make_engine(database_url())


@contextmanager
def connect(engine: Engine | None = None) -> Iterator[Connection]:
    """Kết nối trong một transaction: commit khi xong, rollback khi lỗi."""
    with (engine or get_engine()).begin() as conn:
        yield conn
