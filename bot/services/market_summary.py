"""Dữ liệu cho /thitruong và bản tóm tắt 17:15 (ARCHITECTURE §8.1, §9.3) — không import telegram.

Đọc các bảng task `build_market` đã tính sẵn: trạng thái thị trường, độ rộng, ngành mạnh/yếu, số mã tăng/giảm.
Khối ngoại chưa có (chưa có pipeline `update_foreign_flow`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from core import paths
from core.storage import Storage, get_cached_storage

TOP_SECTORS = 3
BREADTH_LOOKBACK = 5  # so độ rộng với 5 phiên trước


@dataclass(frozen=True)
class SectorLine:
    sector: str
    ret_3m: float
    pct_above_ma50: float | None
    n: int


@dataclass
class MarketSummary:
    date: date
    close: float
    change_1d: float | None  # %
    ret_1m: float | None  # %
    regime: str
    reason: str
    breadth: float | None
    breadth_before: float | None  # BREADTH_LOOKBACK phiên trước
    above_ma200: bool | None
    up: int | None = None
    down: int | None = None
    flat: int | None = None
    others: list[tuple[str, float, float | None]] = field(default_factory=list)  # (chỉ số, điểm, % 1 phiên)
    strong: list[SectorLine] = field(default_factory=list)
    weak: list[SectorLine] = field(default_factory=list)
    sectors: int = 0


def _f(x) -> float | None:
    return float(x) if x is not None and pd.notna(x) else None


def _pct(now, before) -> float | None:
    return (float(now) / float(before) - 1) * 100 if pd.notna(now) and pd.notna(before) and before else None


def _sector(r) -> SectorLine:
    return SectorLine(str(r["sector"]), float(r["ret_3m_median"]), _f(r.get("pct_above_ma50")), int(r["n"]))


def build(storage: Storage | None = None) -> MarketSummary | None:
    """None nếu chưa chạy task build_market."""
    storage = storage or get_cached_storage()
    if not storage.exists(paths.FEATURES_MARKET):
        return None
    m = storage.read_parquet(paths.FEATURES_MARKET).sort_values("date").reset_index(drop=True)
    last = m.iloc[-1]
    prev = m.iloc[-2] if len(m) > 1 else None
    month = m.iloc[-22] if len(m) > 21 else None
    before = m.iloc[-1 - BREADTH_LOOKBACK] if len(m) > BREADTH_LOOKBACK else None
    s = MarketSummary(
        date=pd.Timestamp(last["date"]).date(),
        close=float(last["close"]),
        change_1d=_pct(last["close"], prev["close"]) if prev is not None else None,
        ret_1m=_pct(last["close"], month["close"]) if month is not None else None,
        regime=str(last["regime"]),
        reason=str(last["regime_reason"]),
        breadth=_f(last["breadth"]),
        breadth_before=_f(before["breadth"]) if before is not None else None,
        above_ma200=bool(last["close"] > last["ma200"]) if pd.notna(last["ma200"]) else None,
    )
    for name, label in (("VN30", "VN30"), ("HNXINDEX", "HNX-Index")):
        key = paths.index_processed(name)
        if storage.exists(key):
            df = storage.read_parquet(key, columns=["date", "close"]).sort_values("date").tail(2)
            if len(df) and pd.Timestamp(df["date"].iloc[-1]).date() == s.date:
                chg = _pct(df["close"].iloc[-1], df["close"].iloc[0]) if len(df) == 2 else None
                s.others.append((label, float(df["close"].iloc[-1]), chg))
    if storage.exists(paths.FEATURES_TICKERS):
        t = storage.read_parquet(paths.FEATURES_TICKERS)
        if "ret_1d" in t:
            today = t[t["active"] & (pd.to_datetime(t["date"]).dt.date == s.date)]["ret_1d"].dropna()
            s.up, s.down = int((today > 0).sum()), int((today < 0).sum())
            s.flat = int((today == 0).sum())
    if storage.exists(paths.FEATURES_SECTORS):
        sec = storage.read_parquet(paths.FEATURES_SECTORS).sort_values("rank")
        sec = sec[sec["n"] >= 3]  # ngành quá ít mã: trung vị không đại diện
        s.sectors = len(sec)
        s.strong = [_sector(r) for _, r in sec.head(TOP_SECTORS).iterrows()]
        if len(sec) >= 2 * TOP_SECTORS:  # đủ ngành để nhóm mạnh và nhóm yếu không trùng nhau
            s.weak = [_sector(r) for _, r in sec.tail(TOP_SECTORS).iloc[::-1].iterrows()]
    return s
