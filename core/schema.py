"""Bảng của ứng dụng (ARCHITECTURE §4.3) — định nghĩa một lần, chạy được trên PostgreSQL và SQLite.

Dữ liệu thị trường (giá, tin, BCTC) KHÔNG nằm ở đây mà ở kho file (core/storage.py).
Ở đây chỉ có phần "sống" của bot: người dùng, theo dõi, danh mục, cảnh báo đã gửi, hàng đợi tin, nhật ký job.
"""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

# JSONB trên PostgreSQL (truy vấn được bên trong), JSON (text) trên SQLite
Json = JSON().with_variant(JSONB(), "postgresql")


def _now() -> Column:
    return Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now())


def _user_fk() -> Column:
    return Column("telegram_id", BigInteger, ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False)


users = Table(
    "users",
    metadata,
    # ID Telegram có thể vượt 2^31 → BigInteger
    Column("telegram_id", BigInteger, primary_key=True, autoincrement=False),
    _now(),
    Column("tier", String(16), nullable=False, server_default="public"),
    Column("settings", Json, nullable=False, server_default="{}"),
    CheckConstraint("tier IN ('public', 'premium', 'admin')", name="ck_users_tier"),
)

watchlist = Table(
    "watchlist",
    metadata,
    _user_fk(),
    Column("ticker", String(10), nullable=False),
    Column("rules", Json, nullable=False, server_default="{}"),
    _now(),
    PrimaryKeyConstraint("telegram_id", "ticker"),
)

portfolio = Table(
    "portfolio",
    metadata,
    _user_fk(),
    Column("ticker", String(10), nullable=False),
    Column("quantity", Float, nullable=False),
    Column("avg_price", Float),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    PrimaryKeyConstraint("telegram_id", "ticker"),
    CheckConstraint("quantity >= 0", name="ck_portfolio_quantity"),
)

alerts_sent = Table(
    "alerts_sent",
    metadata,
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True),
    _user_fk(),
    Column("ticker", String(10), nullable=False),
    Column("alert_type", String(32), nullable=False),
    Column("dedup_key", String(200), nullable=False),
    Column("sent_at", DateTime(timezone=True), nullable=False),
    Column("payload", Json),
    UniqueConstraint("telegram_id", "dedup_key", name="uq_alerts_sent_dedup"),
    Index("ix_alerts_sent_lookup", "telegram_id", "ticker", "alert_type", "sent_at"),
)

news_inbox = Table(
    "news_inbox",
    metadata,
    Column("news_id", String(100), primary_key=True),
    Column("ticker", String(10)),
    Column("source", String(50), nullable=False),
    Column("received_at", DateTime(timezone=True), nullable=False),
    Column("status", String(16), nullable=False, server_default="new"),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("payload", Json),
    Column("error", Text),
    CheckConstraint("status IN ('new', 'processing', 'done', 'failed')", name="ck_news_inbox_status"),
    Index("ix_news_inbox_status", "status", "received_at"),
)

bars_1m = Table(
    "bars_1m",
    metadata,
    Column("ticker", String(10), nullable=False),
    Column("ts", DateTime(timezone=True), nullable=False),
    Column("open", Float),
    Column("high", Float),
    Column("low", Float),
    Column("close", Float),
    Column("volume", Float),
    Column("value", Float),
    PrimaryKeyConstraint("ticker", "ts"),
)

job_runs = Table(
    "job_runs",
    metadata,
    Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True),
    Column("task", String(64), nullable=False),
    Column("run_date", String(10), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    Column("status", String(16), nullable=False),
    Column("error", Text),
    CheckConstraint("status IN ('running', 'done', 'failed')", name="ck_job_runs_status"),
    Index("ix_job_runs_task_date", "task", "run_date"),
)
