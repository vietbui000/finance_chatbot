"""Phân tích danh mục tự nhập cho /danhmuc (ARCHITECTURE §8.4) — không import telegram.

- Tỉ trọng theo mã và ngành; cảnh báo > 30% vào một mã, > 50% vào một ngành.
- Mức lỗ trong 1 tháng xấu (VaR lịch sử 95%) của **cả danh mục**: dựng chuỗi giá trị danh mục với khối lượng hiện tại
  rồi lấy phân vị 5% lợi suất 21 phiên trong 3 năm — đã tính việc các mã bù trừ nhau. So với tổng VaR từng mã
  (giả sử mọi mã cùng xấu một lúc) để thấy đa dạng hoá giúp được bao nhiêu.
- Tương quan lợi suất ngày 1 năm giữa các mã: trung bình và các cặp đi cùng nhau nhiều (đa dạng hoá thật hay giả).
- Thanh khoản: số phiên để bán hết từng mã nếu mỗi phiên không vượt 10% GTGD trung bình.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from itertools import combinations

import pandas as pd

from bot.services import market
from bot.services.users import Holding
from core import tickers
from core.storage import Storage, get_cached_storage
from features import risk

log = logging.getLogger(__name__)

TICKER_MAX = 30.0  # % một mã
SECTOR_MAX = 50.0  # % một ngành
CORR_HIGH = 0.7  # cặp đi cùng nhau
CORR_AVG_HIGH = 0.5
SELL_DAYS_SLOW = 5.0
STALE_FILL = 5  # mã không giao dịch vài phiên: giữ giá phiên trước


@dataclass(frozen=True)
class Position:
    ticker: str
    quantity: float
    price: float
    value: float
    weight: float  # %
    sector: str | None
    vol20: float | None
    var95_month: float | None
    days_to_sell: float | None


@dataclass
class Report:
    date: date
    total: float
    positions: list[Position]  # giá trị lớn trước
    sectors: list[tuple[str, float]]  # (ngành, tỉ trọng %) lớn trước
    var95_month: float | None = None  # %, cả danh mục
    var_undiversified: float | None = None  # % — tổng có trọng số VaR từng mã
    worst_month_1y: float | None = None  # %, cả danh mục
    months: int = 0  # số cửa sổ 21 phiên dùng cho VaR
    avg_corr: float | None = None
    pairs: list[tuple[str, str, float]] = field(default_factory=list)  # cặp tương quan cao nhất
    short_history: list[str] = field(default_factory=list)  # mã chưa đủ 1 năm → VaR danh mục chưa tính được
    missing: list[str] = field(default_factory=list)  # mã không còn dữ liệu giá
    warnings: list[str] = field(default_factory=list)

    def left_after_bad_month(self) -> float | None:
        return None if self.var95_month is None else self.total * (1 + self.var95_month / 100)


def _closes(frames: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Bảng giá đóng cửa (ngày × mã); mã không giao dịch vài phiên giữ giá phiên trước."""
    cols = {t: df.set_index("date")["close"].astype(float) for t, df in frames.items()}
    wide = pd.concat(cols, axis=1).sort_index()
    return wide.ffill(limit=STALE_FILL)


def portfolio_series(closes: pd.DataFrame, qty: dict[str, float]) -> pd.Series:
    """Giá trị danh mục theo ngày với khối lượng hiện tại — chỉ những ngày mọi mã đều có giá."""
    q = pd.Series(qty)[closes.columns]
    full = closes.dropna()
    return (full * q).sum(axis=1)


def correlations(closes: pd.DataFrame, n: int = risk.YEAR) -> tuple[float | None, list[tuple[str, str, float]]]:
    """(tương quan trung bình các cặp, các cặp ≥ CORR_HIGH — cao nhất trước, tối đa 3)."""
    if closes.shape[1] < 2:
        return None, []
    r = closes.pct_change(fill_method=None).tail(n)
    c = r.corr(min_periods=60)
    vals = [(a, b, float(c.loc[a, b])) for a, b in combinations(c.columns, 2) if pd.notna(c.loc[a, b])]
    if not vals:
        return None, []
    avg = sum(v for *_, v in vals) / len(vals)
    high = sorted((v for v in vals if v[2] >= CORR_HIGH), key=lambda v: -v[2])[:3]
    return avg, high


def analyse(holdings: list[Holding], storage: Storage | None = None) -> Report | None:
    """None nếu danh mục rỗng hoặc không mã nào có dữ liệu giá."""
    storage = storage or get_cached_storage()
    qty = {h.ticker: h.quantity for h in holdings if h.quantity > 0}
    if not qty:
        return None

    def load(t: str) -> pd.DataFrame | None:
        try:
            df = market.load_prices(t, storage)
        except Exception:
            log.warning("danhmuc: không đọc được giá %s", t, exc_info=True)
            return None
        return df if not df.empty else None

    with ThreadPoolExecutor(6) as pool:
        loaded = dict(zip(qty, pool.map(load, qty), strict=True))
    frames = {t: df for t, df in loaded.items() if df is not None}
    missing = sorted(set(qty) - set(frames))
    if not frames:
        return None
    qty = {t: qty[t] for t in frames}

    profiles = {t: risk.profile(df) for t, df in frames.items()}
    values = {t: qty[t] * float(df["close"].iloc[-1]) for t, df in frames.items()}
    total = sum(values.values())
    positions = sorted(
        (
            Position(
                ticker=t,
                quantity=qty[t],
                price=float(frames[t]["close"].iloc[-1]),
                value=values[t],
                weight=values[t] / total * 100,
                sector=tickers.sector_of(t),
                vol20=profiles[t].vol20,
                var95_month=profiles[t].var95_month,
                days_to_sell=risk.days_to_sell(values[t], profiles[t].avg_value_20),
            )
            for t in frames
        ),
        key=lambda p: -p.value,
    )
    by_sector: dict[str, float] = {}
    for p in positions:
        key = p.sector or "Chưa phân ngành"
        by_sector[key] = by_sector.get(key, 0.0) + p.weight
    sectors = sorted(by_sector.items(), key=lambda kv: -kv[1])

    closes = _closes(frames)
    last_day = max(df["date"].iloc[-1] for df in frames.values())
    rep = Report(pd.Timestamp(last_day).date(), total, positions, sectors, missing=missing)

    short = [t for t, pr in profiles.items() if pr.var95_month is None]
    rep.short_history = sorted(short)
    if not short:
        series = portfolio_series(closes, qty)
        rep.var95_month = risk.var_month(series)
        rep.worst_month_1y = risk.worst_month(series)
        rep.months = int(risk.period_returns(series.tail(risk.VAR_WINDOW + risk.MONTH)).notna().sum())
        rep.var_undiversified = sum(p.weight / 100 * p.var95_month for p in positions)
    rep.avg_corr, rep.pairs = correlations(closes)
    rep.warnings = warnings(rep)
    return rep


def warnings(r: Report) -> list[str]:
    out = []
    for p in r.positions:
        if p.weight > TICKER_MAX and len(r.positions) > 1:
            out.append(
                f"{p.ticker} chiếm {p.weight:.0f}% danh mục (trên {TICKER_MAX:.0f}%): "
                "kết quả phụ thuộc nhiều vào một mã."
            )
    if len(r.positions) == 1:
        out.append("Danh mục chỉ có 1 mã: toàn bộ rủi ro dồn vào một công ty.")
    for s, w in r.sectors:
        if w > SECTOR_MAX and len(r.positions) > 1:
            out.append(
                f"Ngành {s} chiếm {w:.0f}% (trên {SECTOR_MAX:.0f}%): tin xấu của ngành ảnh hưởng gần cả danh mục."
            )
    if r.avg_corr is not None and r.avg_corr >= CORR_AVG_HIGH:
        out.append(
            f"Các mã thường lên xuống cùng nhau (tương quan TB {f'{r.avg_corr:.2f}'.replace('.', ',')}): "
            "đa dạng hoá ít tác dụng khi thị trường giảm."
        )
    for p in r.positions:
        if p.days_to_sell is not None and p.days_to_sell > SELL_DAYS_SLOW:
            out.append(
                f"{p.ticker} thanh khoản thấp so với khối lượng bạn nhập: "
                f"cần ~{p.days_to_sell:.0f} phiên để bán hết (mỗi phiên ≤ 10% GTGD)."
            )
    return out
