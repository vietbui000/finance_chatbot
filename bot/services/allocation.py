"""Dữ liệu cho /danhmuc phanbo — chia tỉ trọng theo rủi ro (`ml/allocation.py`), không import telegram.

Với các mã người dùng đưa (hoặc các mã trong danh mục tự nhập): tỉ trọng theo 3 cách (chia đều, theo độ dao động,
cân bằng rủi ro), số tiền cho mỗi mã với số vốn, và mức lỗ trong 1 tháng xấu (VaR lịch sử 95%) của từng phương án —
tính trên chuỗi giá trị danh mục giả định giữ đúng tỉ trọng đó trong 3 năm qua (cân lại mỗi ngày, chưa trừ phí).
Không dự báo lợi suất: chỉ dùng độ dao động và tương quan quá khứ.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from bot.services import market
from bot.services import portfolio as PF
from core import tickers
from core.storage import Storage, get_cached_storage
from features import risk
from ml import allocation as AL

log = logging.getLogger(__name__)

DEFAULT_CAPITAL = 100e6


@dataclass(frozen=True)
class Evidence:
    """Kết quả `python -m ml.allocation evaluate` (reports/research/allocation/20261208-232559.md) — cập nhật khi
    chạy lại."""

    period: str = "2014–2026"
    draws: int = 200
    names: int = 8
    dd_equal: float = -26.0  # % sụt giảm lớn nhất trong năm, trung vị
    dd_inverse_vol: float = -24.2
    dd_risk_parity: float = -24.3
    iv_better_dd: float = 89.0  # % danh mục theo dao động sụt ít hơn chia đều
    years_better: str = "13/13"  # số năm trung vị sụt ít hơn chia đều
    crash_year: str = "2022"
    crash_equal: float = -68.0
    crash_inverse_vol: float = -64.0


EVIDENCE = Evidence()
MIN_NAMES = 2
MAX_NAMES = 15


@dataclass
class Method:
    key: str
    weights: dict[str, float]  # tổng 1
    vol_month: float | None = None  # % dao động 1 tháng của cả danh mục
    var95_month: float | None = None  # %, âm = lỗ
    worst_month_1y: float | None = None  # %


@dataclass
class Plan:
    date: date
    tickers: list[str]  # thứ tự hiển thị
    capital: float
    methods: list[Method]
    current: dict[str, float] | None = None  # tỉ trọng hiện tại (từ khối lượng tự nhập), tổng 1
    sectors: dict[str, str | None] = field(default_factory=dict)
    vol_day: dict[str, float] = field(default_factory=dict)  # % dao động ngày 1 năm của từng mã
    short_history: list[str] = field(default_factory=list)  # chưa đủ lịch sử → không chia
    missing: list[str] = field(default_factory=list)
    ticker_cap: float = 1.0  # trần mỗi mã thực tế (ml.allocation.effective_ticker_cap)

    def method(self, key: str) -> Method:
        return next(m for m in self.methods if m.key == key)


def _risk(rets: pd.DataFrame, w: pd.Series) -> tuple[float | None, float | None, float | None]:
    """(dao động 1 tháng %, VaR 1 tháng %, tháng xấu nhất 1 năm %) của danh mục giữ tỉ trọng w."""
    r = rets[w.index].fillna(0.0) @ w
    value = (1 + r).cumprod()
    vol = float(r.tail(risk.YEAR).std() * np.sqrt(risk.MONTH) * 100)
    return vol, risk.var_month(value), risk.worst_month(value)


def build(
    names: list[str], quantities: dict[str, float] | None = None, capital: float | None = None,
    storage: Storage | None = None,
) -> Plan | None:  # fmt: skip
    """None nếu ít hơn MIN_NAMES mã có đủ dữ liệu."""
    storage = storage or get_cached_storage()
    names = list(dict.fromkeys(names))[:MAX_NAMES]

    def load(t: str) -> pd.DataFrame | None:
        try:
            df = market.load_prices(t, storage)
        except Exception:
            log.warning("phanbo: không đọc được giá %s", t, exc_info=True)
            return None
        return df if not df.empty else None

    with ThreadPoolExecutor(6) as pool:
        frames = {t: df for t, df in zip(names, pool.map(load, names), strict=True) if df is not None}
    missing = [t for t in names if t not in frames]
    if len(frames) < MIN_NAMES:
        return None
    closes = PF._closes(frames).tail(risk.VAR_WINDOW + risk.MONTH + 1)
    rets = closes.pct_change(fill_method=None).iloc[1:]
    ok = [t for t in frames if rets[t].tail(AL.COV_WINDOW).notna().sum() >= AL.MIN_OBS]
    short = [t for t in frames if t not in ok]
    if len(ok) < MIN_NAMES:
        return None
    sectors = {t: tickers.sector_of(t) for t in ok}
    last = {t: float(frames[t]["close"].iloc[-1]) for t in ok}
    current = None
    if quantities:
        val = {t: quantities.get(t, 0.0) * last[t] for t in ok}
        total = sum(val.values())
        if total > 0:
            current = {t: v / total for t, v in val.items()}
            capital = capital or total
    plan = Plan(
        date=pd.Timestamp(max(frames[t]["date"].iloc[-1] for t in ok)).date(),
        tickers=ok,
        capital=capital or DEFAULT_CAPITAL,
        methods=[],
        current=current,
        sectors=sectors,
        vol_day={t: float(rets[t].tail(risk.YEAR).std() * 100) for t in ok},
        short_history=short,
        missing=missing,
        ticker_cap=AL.effective_ticker_cap(len(ok)),
    )
    r = rets[ok]
    for key in AL.METHODS:
        w = AL.weights(key, r.tail(AL.COV_WINDOW), sectors).reindex(ok).fillna(0.0)
        plan.methods.append(Method(key, w.to_dict(), *_risk(r, w)))
    if current:
        plan.methods.insert(0, Method("current", current, *_risk(r, pd.Series(current).reindex(ok).fillna(0.0))))
    order = plan.method("risk_parity").weights
    plan.tickers = sorted(ok, key=lambda t: -order[t])
    return plan
