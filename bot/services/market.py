"""Dữ liệu giá cho bot — đọc processed/prices, không import telegram."""

from __future__ import annotations

import difflib
import re
import time
from dataclasses import dataclass
from datetime import date

import pandas as pd

from core import paths, tickers
from core.storage import Storage, get_cached_storage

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


AVAILABLE_TTL = 600  # giây — danh sách mã chỉ đổi khi pipeline chạy (ARCHITECTURE §8.5: cache 10 phút)
_available_cache: dict[int, tuple[float, list[str]]] = {}


def available(storage: Storage | None = None) -> list[str]:
    """Các mã đã có dữ liệu giá (nhớ tạm 10 phút: liệt kê ~1.500 file trên MinIO mất ~1 s)."""
    storage = storage or get_cached_storage()
    hit = _available_cache.get(id(storage))
    if hit and time.monotonic() - hit[0] < AVAILABLE_TTL:
        return hit[1]
    prefix = "processed/prices/"
    out = sorted(k[len(prefix) : -len(".parquet")] for k in storage.list(prefix) if k.endswith(".parquet"))
    _available_cache[id(storage)] = (time.monotonic(), out)
    return out


def resolve(text: str, storage: Storage | None = None) -> Resolved:
    """Chuẩn hoá mã người dùng gõ; gợi ý mã gần giống nếu không có."""
    t = tickers.normalize(text)
    have = available(storage)
    if t in have:
        return Resolved(t, True, [])
    known = _TICKER_RE.match(t) is not None and tickers.is_valid(t)
    return Resolved(None, known, suggest(t, have))


def _common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        n += 1
    return n


def suggest(t: str, have: list[str], n: int = 3) -> list[str]:
    """Mã gần giống; ưu tiên trùng phần đầu (người dùng hay gõ sai chữ cuối: FPX → FPT)."""
    m = difflib.SequenceMatcher(b=t)
    scored = []
    for c in have:
        m.set_seq1(c)
        if m.ratio() >= 0.5:
            scored.append((-_common_prefix(t, c), -m.ratio(), c))
    return [c for *_, c in sorted(scored)[:n]]


def load_prices(ticker: str, storage: Storage | None = None) -> pd.DataFrame:
    storage = storage or get_cached_storage()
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
