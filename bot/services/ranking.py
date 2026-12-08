"""Dữ liệu cho /xephang — xếp hạng bản 0 (`ml/ranking.py`), không import telegram.

Đọc cột `score_v0`, `score_rank` mà task `build_market` đã tính sẵn trong features/market/tickers.parquet.
Mỗi mã kèm rủi ro (dao động, khoảng cách tới đỉnh 52 tuần, dấu hiệu thống kê) — ARCHITECTURE §9.5.

Bằng chứng lấy từ báo cáo kiểm chứng 08/12/2026 (`reports/research/ranking_v0/20261208-205841.md`, dữ liệu
trước holdout) và holdout (`reports/research/ranking_v0_holdout/20261208-212505.md`). Khi chạy lại
`python -m ml.ranking evaluate`, cập nhật số ở EVIDENCE.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from bot.glossary import normalize
from bot.services import signals as SG
from core import paths
from core.storage import Storage, get_cached_storage

TOP_N = 10


@dataclass(frozen=True)
class Evidence:
    period: str = "2013 – 6/2026"
    top_annual: float = 15.7  # %/năm, top 10 giữ 1 tháng (21 phiên), sau phí
    equal_annual: float = 0.3  # chia đều mọi mã đủ thanh khoản
    vnindex_annual: float = 11.8  # chỉ số giá, chưa gồm cổ tức
    worst_year: str = "2022"
    worst_year_return: float = -15.0
    max_drawdown: float = -28.7
    weekly_annual: float = 7.3  # đổi mỗi tuần: phí ăn mất phần lớn
    years_beat_vnindex: str = "10/14"
    # holdout (6 tháng khoá, mở một lần 08/12/2026: reports/research/ranking_v0_holdout/20261208-212505.md)
    holdout_period: str = "7–12/2026"
    holdout_top: float = 2.9  # tổng lợi suất, top 10 giữ 21 phiên, sau phí
    holdout_equal: float = -6.9
    holdout_vnindex: float = -12.0


EVIDENCE = Evidence()


@dataclass(frozen=True)
class RankLine:
    ticker: str
    sector: str | None
    score: float
    rank: int
    close: float
    vol_pct: float | None  # dao động ngày 60 phiên, %
    from_high_pct: float | None  # so với đỉnh 52 tuần, % (≤ 0)
    flagged: list[str] = field(default_factory=list)  # nhãn dấu hiệu thống kê


@dataclass
class Ranking:
    date: date
    universe: int  # số mã được xếp hạng
    lines: list[RankLine]
    sector: str | None = None  # ngành đang lọc
    candidates: list[str] = field(default_factory=list)  # ngành để chọn (gõ mơ hồ hoặc không khớp)
    matched: bool = False  # candidates là các ngành khớp (False: không khớp, candidates = mọi ngành)


def _f(x) -> float | None:
    return float(x) if x is not None and pd.notna(x) else None


def sectors(snap: pd.DataFrame) -> list[str]:
    s = snap.loc[snap["score_v0"].notna(), "sector"].dropna()
    return sorted(s.unique().tolist())


def match_sector(query: str, names: list[str]) -> list[str]:
    """Ngành khớp với chữ người dùng gõ (bỏ dấu, không phân biệt hoa thường); trùng tên đầy đủ → một ngành."""
    q = normalize(query)
    if not q:
        return []
    exact = [n for n in names if normalize(n) == q]
    return exact or [n for n in names if q in normalize(n)]


def _line(r) -> RankLine:
    vol = _f(r.get("vol60"))
    high = _f(r.get("dist_52w_high"))
    a = SG.assess(r.to_dict())
    return RankLine(
        ticker=str(r["ticker"]),
        sector=r.get("sector") if isinstance(r.get("sector"), str) else None,
        score=float(r["score_v0"]),
        rank=int(r["score_rank"]),
        close=float(r["close"]),
        vol_pct=None if vol is None else vol * 100,
        from_high_pct=None if high is None else (high - 1) * 100,
        flagged=[s.label for s in a.flagged],
    )


def build(sector_query: str | None = None, storage: Storage | None = None, n: int = TOP_N) -> Ranking | None:
    """None nếu chưa có điểm (chưa chạy build_market bản mới hoặc quá ít mã)."""
    storage = storage or get_cached_storage()
    if not storage.exists(paths.FEATURES_TICKERS):
        return None
    snap = storage.read_parquet(paths.FEATURES_TICKERS)
    if "score_v0" not in snap or snap["score_v0"].notna().sum() == 0:
        return None
    ranked = snap[snap["score_v0"].notna()].sort_values(["score_rank", "ticker"])
    out = Ranking(date=pd.Timestamp(ranked["date"].max()).date(), universe=len(ranked), lines=[])
    if sector_query:
        found = match_sector(sector_query, sectors(snap))
        if len(found) != 1:
            out.candidates, out.matched = found or sectors(snap), bool(found)
            return out
        out.sector = found[0]
        ranked = ranked[ranked["sector"] == out.sector]
    out.lines = [_line(r) for _, r in ranked.head(n).iterrows()]
    return out
