"""Người dùng, cài đặt và danh mục tự nhập (ARCHITECTURE §4.3, §10.2) — bảng `users`, `portfolio` trong app.db.

Chỉ lưu `telegram_id`, cài đặt (vd. đăng ký nhận tóm tắt thị trường) và danh mục **do người dùng tự nhập**.
`/xoadulieu` xoá dòng `users` → các bảng con (danh mục, theo dõi, cảnh báo đã gửi) tự xoá theo (ON DELETE CASCADE).

Không import telegram. Mọi hàm nhận `engine` tuỳ chọn (test truyền engine SQLite tạm).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Engine, delete, func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from core.db import connect
from core.schema import alerts_sent, portfolio, users, watchlist

MARKET_SUMMARY = "market_summary"  # khoá trong settings: nhận tóm tắt thị trường 17:15
MAX_HOLDINGS = 30


@dataclass(frozen=True)
class Holding:
    ticker: str
    quantity: float
    avg_price: float | None = None


def _insert(conn, table):
    if conn.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        return pg_insert(table)
    return sqlite_insert(table)


def ensure_user(telegram_id: int, engine: Engine | None = None) -> None:
    with connect(engine) as conn:
        conn.execute(_insert(conn, users).values(telegram_id=telegram_id).on_conflict_do_nothing())


def get_settings(telegram_id: int, engine: Engine | None = None) -> dict:
    with connect(engine) as conn:
        s = conn.execute(select(users.c.settings).where(users.c.telegram_id == telegram_id)).scalar()
    return dict(s or {})


def set_setting(telegram_id: int, key: str, value, engine: Engine | None = None) -> None:
    ensure_user(telegram_id, engine)
    with connect(engine) as conn:
        s = dict(conn.execute(select(users.c.settings).where(users.c.telegram_id == telegram_id)).scalar() or {})
        if value is None:
            s.pop(key, None)
        else:
            s[key] = value
        conn.execute(update(users).where(users.c.telegram_id == telegram_id).values(settings=s))


def subscribers(key: str = MARKET_SUMMARY, engine: Engine | None = None) -> list[int]:
    """telegram_id của người bật cài đặt `key` (lọc trong Python: JSON trên SQLite/PostgreSQL khác cú pháp)."""
    with connect(engine) as conn:
        rows = conn.execute(select(users.c.telegram_id, users.c.settings)).all()
    return sorted(tid for tid, s in rows if (s or {}).get(key))


# ---------------------------------------------------------------- danh mục


def holdings(telegram_id: int, engine: Engine | None = None) -> list[Holding]:
    with connect(engine) as conn:
        rows = conn.execute(
            select(portfolio.c.ticker, portfolio.c.quantity, portfolio.c.avg_price)
            .where(portfolio.c.telegram_id == telegram_id)
            .order_by(portfolio.c.ticker)
        ).all()
    return [Holding(t, float(q), None if p is None else float(p)) for t, q, p in rows]


class TooManyHoldings(ValueError):
    pass


def set_holdings(telegram_id: int, items: dict[str, float], engine: Engine | None = None) -> None:
    """Ghi khối lượng cho từng mã (ghi đè); khối lượng 0 → bỏ mã khỏi danh mục."""
    ensure_user(telegram_id, engine)
    with connect(engine) as conn:
        have = set(conn.execute(select(portfolio.c.ticker).where(portfolio.c.telegram_id == telegram_id)).scalars())
        after = (have | {t for t, q in items.items() if q > 0}) - {t for t, q in items.items() if q <= 0}
        if len(after) > MAX_HOLDINGS:
            raise TooManyHoldings(f"Danh mục tối đa {MAX_HOLDINGS} mã")
        for t, q in items.items():
            if q <= 0:
                conn.execute(delete(portfolio).where(portfolio.c.telegram_id == telegram_id, portfolio.c.ticker == t))
                continue
            stmt = _insert(conn, portfolio).values(telegram_id=telegram_id, ticker=t, quantity=q)
            conn.execute(
                stmt.on_conflict_do_update(
                    index_elements=["telegram_id", "ticker"], set_={"quantity": q, "updated_at": func.now()}
                )
            )


def remove_holdings(telegram_id: int, tickers: list[str] | None = None, engine: Engine | None = None) -> int:
    """Bỏ các mã (None = cả danh mục). Trả về số dòng đã xoá."""
    with connect(engine) as conn:
        q = delete(portfolio).where(portfolio.c.telegram_id == telegram_id)
        if tickers is not None:
            q = q.where(portfolio.c.ticker.in_(tickers))
        return conn.execute(q).rowcount


# ---------------------------------------------------------------- /xoadulieu


def data_summary(telegram_id: int, engine: Engine | None = None) -> dict[str, int]:
    """Đếm dữ liệu đang lưu của người dùng (để hỏi lại trước khi xoá)."""
    with connect(engine) as conn:

        def n(t) -> int:
            return conn.execute(select(func.count()).select_from(t).where(t.c.telegram_id == telegram_id)).scalar()

        return {"user": n(users), "portfolio": n(portfolio), "watchlist": n(watchlist), "alerts": n(alerts_sent)}


def delete_user(telegram_id: int, engine: Engine | None = None) -> bool:
    """Xoá mọi dữ liệu của người dùng. True nếu có dữ liệu để xoá."""
    with connect(engine) as conn:
        # Xoá bảng con trước cho chắc (không phụ thuộc PRAGMA foreign_keys của SQLite)
        for t in (portfolio, watchlist, alerts_sent):
            conn.execute(delete(t).where(t.c.telegram_id == telegram_id))
        return conn.execute(delete(users).where(users.c.telegram_id == telegram_id)).rowcount > 0
