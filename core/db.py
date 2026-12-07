"""SQLite của ứng dụng (ARCHITECTURE §4.3): `data/app.db`, chế độ WAL.

Migration là các file `core/migrations/NNN_ten.sql`, áp dụng theo thứ tự số;
phiên bản hiện tại lưu trong `PRAGMA user_version`.

Dùng:
    from core.db import connect
    with connect() as conn:
        conn.execute("INSERT INTO users(telegram_id) VALUES (?)", (123,))
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from core.config import get_settings

log = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_MIG_RE = re.compile(r"^(\d{3})_[a-z0-9_]+\.sql$")


def _migrations() -> list[tuple[int, Path]]:
    out = []
    for p in sorted(MIGRATIONS_DIR.glob("*.sql")):
        m = _MIG_RE.match(p.name)
        if not m:
            raise ValueError(f"Tên migration sai quy ước NNN_ten.sql: {p.name}")
        out.append((int(m.group(1)), p))
    versions = [v for v, _ in out]
    if versions != list(range(1, len(versions) + 1)):
        raise ValueError(f"Số migration phải liên tục từ 001: {versions}")
    return out


def open_db(path: Path | None = None) -> sqlite3.Connection:
    """Mở kết nối, bật WAL + khoá ngoại, và áp dụng migration còn thiếu."""
    path = Path(path or get_settings().db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)  # tự quản lý transaction
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for version, path in _migrations():
        if version <= current:
            continue
        log.info("Áp dụng migration %s", path.name)
        conn.execute("BEGIN")
        try:
            for stmt in path.read_text(encoding="utf-8").split(";"):
                if stmt.strip():
                    conn.execute(stmt)
            conn.execute(f"PRAGMA user_version = {version}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        current = version
    return current


@contextmanager
def connect(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Kết nối trong một transaction: commit khi xong, rollback khi lỗi."""
    conn = open_db(path)
    try:
        conn.execute("BEGIN")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def backup(dest: Path, path: Path | None = None) -> None:
    """Sao lưu an toàn khi DB đang mở (dùng API backup, không copy file)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = open_db(path)
    try:
        with sqlite3.connect(dest) as dst:
            src.backup(dst)
    finally:
        src.close()
