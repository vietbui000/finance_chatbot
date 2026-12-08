"""Báo cáo tài chính cho bot — đọc processed/financials, không import telegram."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from core import paths
from core.storage import Storage, get_cached_storage
from pipelines import financials as F


@dataclass(frozen=True)
class PeriodRow:
    label: str  # Q3/2026 hoặc Năm 2025
    revenue: float | None
    profit: float | None  # lợi nhuận sau thuế của cổ đông công ty mẹ
    revenue_yoy: float | None  # % so với cùng kỳ năm trước
    profit_yoy: float | None


@dataclass(frozen=True)
class FinancialSnapshot:
    ticker: str
    company_type: str  # general / bank / securities / insurance
    label: str  # kỳ mới nhất, vd. Q3/2026 / Năm 2025
    published: date
    published_estimated: bool
    periods: list[PeriodRow]  # mới nhất trước
    revenue_ttm: float | None
    profit_ttm: float | None
    profit_ttm_yoy: float | None
    total_assets: float | None
    liabilities: float | None
    equity: float | None
    ratios: dict[str, float] = field(default_factory=dict)  # roe, roa, gross_margin... (phần trăm)
    price: float | None = None
    price_date: date | None = None
    pe: float | None = None
    pb: float | None = None
    annual: bool = False  # mã chỉ có BCTC năm


def _num(x: object) -> float | None:
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def _growth(now: float | None, before: float | None) -> float | None:
    """% tăng trưởng; None khi kỳ trước <= 0 (lỗ → lãi không có % có nghĩa)."""
    if now is None or before is None or before <= 0:
        return None
    return (now / before - 1) * 100


def _ttm(q: pd.DataFrame, col: str, end: int) -> float | None:
    """Tổng 4 quý liên tiếp kết thúc ở dòng `end` (vị trí); None nếu thiếu quý."""
    if col not in q.columns or end < 3:
        return None
    part = q.iloc[end - 3 : end + 1]
    idx = (part["year"] * 4 + part["quarter"]).tolist()
    if idx != list(range(idx[0], idx[0] + 4)) or part[col].isna().any():
        return None
    return float(part[col].sum())


def has_financials(ticker: str, storage: Storage | None = None) -> bool:
    try:
        key = paths.financials_processed("income_statement", "quarter", ticker)
    except ValueError:
        return False
    return (storage or get_cached_storage()).exists(key)


def snapshot(
    ticker: str,
    *,
    storage: Storage | None = None,
    price: float | None = None,
    price_date: date | None = None,
    n_periods: int = 4,
) -> FinancialSnapshot | None:
    """Tóm tắt BCTC quý gần nhất; mã chỉ công bố BCTC năm (nhiều mã UPCOM) thì theo năm.

    None nếu chưa có dữ liệu.
    """
    storage = storage or get_cached_storage()
    period = "quarter"
    inc = F.load("income_statement", period, ticker, storage)
    if inc is None or inc.empty:
        period = "year"
        inc = F.load("income_statement", period, ticker, storage)
        if inc is None or inc.empty:
            return None
    annual = period == "year"
    keys = ["year"] if annual else ["year", "quarter"]
    inc = inc.sort_values(keys).reset_index(drop=True)
    bs = F.load("balance_sheet", period, ticker, storage)
    ratio = F.load("ratio", period, ticker, storage)
    state_key = paths.financials_state(ticker)
    ctype = storage.read_json(state_key).get("company_type", "general") if storage.exists(state_key) else "general"
    rev_col = F.REVENUE.get(ctype, "isa3")

    def val(row: pd.Series | None, col: str) -> float | None:
        return None if row is None else _num(row.get(col))

    def label(r: pd.Series) -> str:
        return f"Năm {int(r['year'])}" if annual else f"Q{int(r['quarter'])}/{int(r['year'])}"

    def same_period_last_year(r: pd.Series) -> pd.Series | None:
        m = inc["year"] == r["year"] - 1
        if not annual:
            m &= inc["quarter"] == r["quarter"]
        return None if not m.any() else inc[m].iloc[0]

    rows = []
    for i in range(len(inc) - 1, max(len(inc) - 1 - n_periods, -1), -1):
        r = inc.iloc[i]
        prev = same_period_last_year(r)
        rev, prof = val(r, rev_col), val(r, F.PARENT_PROFIT)
        rows.append(
            PeriodRow(
                label=label(r),
                revenue=rev,
                profit=prof,
                revenue_yoy=_growth(rev, val(prev, rev_col)),
                profit_yoy=_growth(prof, val(prev, F.PARENT_PROFIT)),
            )
        )

    last = len(inc) - 1
    latest = inc.iloc[last]
    if annual:  # mục "4 quý gần nhất" không áp dụng; lợi nhuận cho P/E = năm gần nhất
        revenue_ttm = profit_ttm = profit_ttm_prev = None
        earnings = val(latest, F.PARENT_PROFIT)
    else:
        revenue_ttm = _ttm(inc, rev_col, last)
        profit_ttm = _ttm(inc, F.PARENT_PROFIT, last)
        profit_ttm_prev = _ttm(inc, F.PARENT_PROFIT, last - 4)
        earnings = profit_ttm

    total_assets = liabilities = equity = None
    if bs is not None and not bs.empty:
        b = bs.sort_values(keys).iloc[-1]
        total_assets, liabilities, equity = val(b, F.TOTAL_ASSETS), val(b, F.LIABILITIES), val(b, F.EQUITY)

    ratios: dict[str, float] = {}
    shares = None
    if ratio is not None and not ratio.empty:
        rr = ratio.sort_values(keys).iloc[-1]
        wanted = {
            "roe": "roe",
            "roa": "roa",
            "gross_margin": "grossMargin",
            "net_margin": "afterTaxProfitMargin",
            "debt_to_equity": "debtToEquity",
            "nim": "netInterestMargin",
            "npl": "npl",
            "casa": "casaRatio",
        }
        for name, col in wanted.items():
            v = _num(rr.get(col))
            if v:  # nguồn ghi 0 cho chỉ số không áp dụng với loại doanh nghiệp
                ratios[name] = v * (1 if name == "debt_to_equity" else 100)
        shares = _num(rr.get("numberOfSharesMktCap"))
    if ctype == "bank":
        ratios.pop("gross_margin", None)  # "biên gộp" không có nghĩa với ngân hàng

    pe = pb = None
    if price and shares:
        mcap = price * shares
        pe = mcap / earnings if earnings and earnings > 0 else None
        pb = mcap / equity if equity and equity > 0 else None

    return FinancialSnapshot(
        ticker=ticker,
        company_type=ctype,
        label=label(latest),
        published=pd.Timestamp(latest["published_date"]).date(),
        published_estimated=bool(latest["published_estimated"]),
        periods=rows,
        revenue_ttm=revenue_ttm,
        profit_ttm=profit_ttm,
        profit_ttm_yoy=_growth(profit_ttm, profit_ttm_prev),
        total_assets=total_assets,
        liabilities=liabilities,
        equity=equity,
        ratios=ratios,
        price=price,
        price_date=price_date,
        pe=pe,
        pb=pb,
        annual=annual,
    )
