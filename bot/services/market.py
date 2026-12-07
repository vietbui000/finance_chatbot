"""Dữ liệu giá cho bot — đọc processed/prices, không import telegram."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from datetime import date

import pandas as pd

from core import paths, tickers
from core.storage import Storage, get_storage

_TICKER_RE = re.compile(r"^[A-Z0-9]{3,10}$")
WEEKS_52 = 250  # số phiên xấp xỉ 52 tuần


@dataclass(frozen=True)
class Resolved:
    ticker: str | None  # mã dùng được (có dữ liệu giá)
    known: bool  # mã có trong danh mục (dù chưa có dữ liệu)
    suggestions: list[str]


@dataclass(frozen=True)
class PriceSnapshot:
    ticker: str
    sector: str | None
    date: date
    open: float
    high: float
    low: float
    close: float
    prev_close: float | None
    volume: float
    value: float
    avg_volume_20: float | None
    high_52w: float
    low_52w: float
    sessions: int  # số phiên có trong dữ liệu

    @property
    def change(self) -> float:
        return 0.0 if self.prev_close is None else self.close - self.prev_close

    @property
    def change_pct(self) -> float:
        return 0.0 if not self.prev_close else (self.close / self.prev_close - 1) * 100

    @property
    def volume_ratio(self) -> float | None:
        return self.volume / self.avg_volume_20 if self.avg_volume_20 else None


def available(storage: Storage | None = None) -> list[str]:
    """Các mã đã có dữ liệu giá."""
    storage = storage or get_storage()
    prefix = "processed/prices/"
    return sorted(k[len(prefix) : -len(".parquet")] for k in storage.list(prefix) if k.endswith(".parquet"))


def resolve(text: str, storage: Storage | None = None) -> Resolved:
    """Chuẩn hoá mã người dùng gõ; gợi ý mã gần giống nếu không có."""
    t = tickers.normalize(text)
    have = available(storage)
    if t in have:
        return Resolved(t, True, [])
    known = _TICKER_RE.match(t) is not None and tickers.is_valid(t)
    suggestions = difflib.get_close_matches(t, have, n=3, cutoff=0.5)
    return Resolved(None, known, suggestions)


def load_prices(ticker: str, storage: Storage | None = None) -> pd.DataFrame:
    storage = storage or get_storage()
    df = storage.read_parquet(paths.price_processed(ticker))
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values("date").reset_index(drop=True)


def snapshot(ticker: str, df: pd.DataFrame) -> PriceSnapshot:
    """Tóm tắt phiên gần nhất từ bảng giá ngày (đã sắp xếp theo ngày)."""
    if df.empty:
        raise ValueError(f"{ticker}: không có dữ liệu giá")
    last = df.iloc[-1]
    prev = df.iloc[-2] if len(df) > 1 else None
    year = df.tail(WEEKS_52)
    vol20 = df["volume"].iloc[-21:-1]  # 20 phiên trước phiên gần nhất
    return PriceSnapshot(
        ticker=ticker,
        sector=tickers.sector_of(ticker),
        date=last["date"].date(),
        open=float(last["open"]),
        high=float(last["high"]),
        low=float(last["low"]),
        close=float(last["close"]),
        prev_close=None if prev is None else float(prev["close"]),
        volume=float(last["volume"]),
        value=float(last["value"]),
        avg_volume_20=float(vol20.mean()) if len(vol20) >= 5 and vol20.mean() > 0 else None,
        high_52w=float(year["high"].max()),
        low_52w=float(year["low"].min()),
        sessions=len(df),
    )
