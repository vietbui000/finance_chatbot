"""Chỉ báo kỹ thuật từ bảng giá ngày (ARCHITECTURE §5) — chỉ dùng pandas, không thư viện ngoài.

Mọi hàm nhận Series/DataFrame giá **đã điều chỉnh** (processed/prices) sắp xếp theo ngày,
trả về Series cùng chỉ mục. Giá trị tại phiên t chỉ dùng dữ liệu đến hết phiên t.

Công thức chuẩn:
- RSI, ATR: làm trơn kiểu Wilder (EMA với alpha = 1/n).
- MACD: EMA12 − EMA26, đường tín hiệu EMA9 của MACD.
- Bollinger: MA20 ± 2 độ lệch chuẩn (độ lệch chuẩn tổng thể, ddof=0).
"""

from __future__ import annotations

import pandas as pd


def sma(close: pd.Series, n: int) -> pd.Series:
    return close.rolling(n, min_periods=n).mean()


def ema(close: pd.Series, n: int) -> pd.Series:
    return close.ewm(span=n, adjust=False, min_periods=n).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = gain / loss
    out = 100 - 100 / (1 + rs)
    # Không có phiên giảm nào → RSI = 100; đi ngang hoàn toàn → 50
    out = out.where(loss != 0, 100.0)
    out = out.where((gain != 0) | (loss != 0), 50.0)
    return out.where(gain.notna())


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    upper, lower = mid + k * sd, mid - k * sd
    width = (upper - lower) / mid
    pct_b = (close - lower) / (upper - lower)
    return pd.DataFrame({"mid": mid, "upper": upper, "lower": lower, "width": width, "pct_b": pct_b})


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def pct_change(close: pd.Series, sessions: int) -> float | None:
    """% thay đổi giá so với `sessions` phiên trước; None nếu chưa đủ dữ liệu."""
    if len(close) <= sessions:
        return None
    before = close.iloc[-1 - sessions]
    return None if before <= 0 else float((close.iloc[-1] / before - 1) * 100)


def last_cross(a: pd.Series, b: pd.Series, lookback: int) -> int:
    """Lần `a` cắt `b` trong `lookback` phiên gần nhất: +1 cắt lên, −1 cắt xuống, 0 không có.

    Nếu có nhiều lần, lấy lần gần nhất.
    """
    above = (a > b).where(a.notna() & b.notna())
    recent = above.tail(lookback + 1).dropna()
    if len(recent) < 2:
        return 0
    changes = recent.astype(int).diff().dropna()
    changes = changes[changes != 0]
    return 0 if changes.empty else int(changes.iloc[-1])
