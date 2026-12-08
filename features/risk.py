"""Chỉ số rủi ro của một mã từ giá điều chỉnh cuối ngày (ARCHITECTURE §9.6) — không cần ML.

    p = profile(prices_df, index_df)      # RiskProfile ở phiên gần nhất
    p.loss_in_bad_month(10_000_000)       # 10 triệu → còn bao nhiêu sau một tháng xấu (VaR 95%)

Định nghĩa (1 tháng = 21 phiên, 1 năm = 252 phiên):
- Dao động ngày: độ lệch chuẩn lợi suất ngày 20 / 60 phiên (%).
- Sụt giảm lớn nhất 1 năm: từ đỉnh xuống đáy trong 252 phiên gần nhất (%, âm).
- Tháng xấu nhất 1 năm: lợi suất 21 phiên thấp nhất (cửa sổ trượt) trong 252 phiên gần nhất.
- VaR 95% 1 tháng (lịch sử): phân vị 5% của lợi suất 21 phiên (cửa sổ trượt) trong 3 năm gần nhất —
  "1 tháng trong 20 tháng tệ hơn mức này". Cần ≥ 1 năm dữ liệu.
- Beta: hiệp phương sai lợi suất ngày với VN-Index / phương sai VN-Index, 252 phiên.
- Thanh khoản: GTGD trung bình 20 phiên; số phiên để bán X đồng nếu không vượt 10% GTGD mỗi phiên.

`var_backtest` kiểm chứng ngược VaR: mỗi tháng tính VaR từ dữ liệu *trước* đó rồi so với tháng tiếp theo —
tỉ lệ vượt nên quanh 5% (tiêu chí GĐ 5).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

MONTH = 21
YEAR = 252
VAR_WINDOW = 3 * YEAR
VAR_MIN = YEAR  # cần ít nhất 1 năm lợi suất 21 phiên
PARTICIPATION = 0.10  # bán không vượt 10% GTGD trung bình mỗi phiên


def _f(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


def returns(close: pd.Series) -> pd.Series:
    return close.pct_change()


def daily_vol(close: pd.Series, n: int = 20) -> float | None:
    """Độ lệch chuẩn lợi suất ngày của n phiên gần nhất, %."""
    r = returns(close).tail(n).dropna()
    return _f(r.std() * 100) if len(r) >= max(5, n // 2) else None


def max_drawdown(close: pd.Series, n: int = YEAR) -> float | None:
    """Sụt giảm lớn nhất (đỉnh → đáy) trong n phiên gần nhất, % (≤ 0)."""
    c = close.tail(n).dropna()
    if len(c) < 20:
        return None
    return _f(((c / c.cummax()) - 1).min() * 100)


def period_returns(close: pd.Series, n: int = MONTH) -> pd.Series:
    """Lợi suất n phiên, cửa sổ trượt (phần tử tại t = close[t] / close[t-n] − 1)."""
    return close / close.shift(n) - 1


def worst_month(close: pd.Series, window: int = YEAR) -> float | None:
    """Lợi suất 21 phiên thấp nhất trong `window` phiên gần nhất, %."""
    r = period_returns(close.tail(window + MONTH)).dropna()
    return _f(r.min() * 100) if len(r) >= MONTH else None


def var_month(close: pd.Series, q: float = 0.05, window: int = VAR_WINDOW) -> float | None:
    """VaR lịch sử 1 tháng: phân vị q của lợi suất 21 phiên trong `window` phiên gần nhất, % (âm = lỗ)."""
    r = period_returns(close.tail(window + MONTH)).dropna()
    return _f(r.quantile(q) * 100) if len(r) >= VAR_MIN else None


def beta(close: pd.Series, index_close: pd.Series, n: int = YEAR) -> float | None:
    """Beta với chỉ số; `close` và `index_close` có index là ngày."""
    df = pd.concat([returns(close), returns(index_close)], axis=1, join="inner").dropna().tail(n)
    if len(df) < 60:
        return None
    var = df.iloc[:, 1].var()
    return _f(df.iloc[:, 0].cov(df.iloc[:, 1]) / var) if var > 0 else None


def days_to_sell(amount: float, avg_value: float | None, participation: float = PARTICIPATION) -> float | None:
    """Số phiên để bán `amount` đồng nếu mỗi phiên không vượt `participation` × GTGD trung bình."""
    if not avg_value or avg_value <= 0:
        return None
    return amount / (avg_value * participation)


@dataclass(frozen=True)
class RiskProfile:
    date: pd.Timestamp
    sessions: int
    vol20: float | None  # %/ngày
    vol60: float | None
    max_drawdown_1y: float | None  # %
    worst_month_1y: float | None  # %
    var95_month: float | None  # %, âm
    beta: float | None
    avg_value_20: float | None  # đồng

    def loss_in_bad_month(self, amount: float = 10_000_000) -> float | None:
        """Số tiền còn lại sau một tháng xấu (VaR 95%): `amount` × (1 + VaR)."""
        return None if self.var95_month is None else amount * (1 + self.var95_month / 100)

    def after_worst_month(self, amount: float = 10_000_000) -> float | None:
        return None if self.worst_month_1y is None else amount * (1 + self.worst_month_1y / 100)


def profile(df: pd.DataFrame, index_df: pd.DataFrame | None = None) -> RiskProfile:
    """`df`: bảng giá điều chỉnh (date, close, value…); `index_df`: VN-Index (date, close)."""
    df = df.sort_values("date")
    close = df.set_index(pd.to_datetime(df["date"]))["close"].astype(float)
    b = None
    if index_df is not None and not index_df.empty:
        idx = index_df.sort_values("date")
        b = beta(close, idx.set_index(pd.to_datetime(idx["date"]))["close"].astype(float))
    value20 = df["value"].tail(20) if "value" in df else pd.Series(dtype=float)
    return RiskProfile(
        date=pd.Timestamp(close.index[-1]),
        sessions=len(close),
        vol20=daily_vol(close, 20),
        vol60=daily_vol(close, 60),
        max_drawdown_1y=max_drawdown(close),
        worst_month_1y=worst_month(close),
        var95_month=var_month(close),
        beta=b,
        avg_value_20=_f(value20.mean()) if len(value20) >= 5 else None,
    )


def var_backtest(close: pd.Series, q: float = 0.05, window: int = VAR_WINDOW, step: int = MONTH) -> pd.DataFrame:
    """Kiểm chứng ngược VaR, không nhìn trước: tại mỗi mốc t (cách nhau `step` phiên), VaR tính từ dữ liệu ≤ t,
    so với lợi suất 21 phiên *sau* t. Trả về bảng (date, var, next_return, exceeded)."""
    close = close.dropna().astype(float)
    r = period_returns(close)
    rows = []
    for t in range(VAR_MIN + MONTH, len(close) - MONTH, step):
        past = r.iloc[max(MONTH, t + 1 - window) : t + 1].dropna()
        if len(past) < VAR_MIN:
            continue
        v = float(past.quantile(q))
        nxt = float(close.iloc[t + MONTH] / close.iloc[t] - 1)
        rows.append((close.index[t], v, nxt, nxt < v))
    return pd.DataFrame(rows, columns=["date", "var", "next_return", "exceeded"])


def exceedance_rate(results: list[pd.DataFrame]) -> tuple[float, int]:
    """(tỉ lệ vượt VaR, số tháng) gộp nhiều mã."""
    df = pd.concat([r for r in results if not r.empty]) if results else pd.DataFrame(columns=["exceeded"])
    return (float(np.mean(df["exceeded"])) if len(df) else float("nan")), len(df)
