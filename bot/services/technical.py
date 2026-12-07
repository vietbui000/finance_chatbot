"""Phân tích kỹ thuật cho bot — tính chỉ báo và phân loại bằng luật cố định, không import telegram.

Phân loại chỉ mô tả trạng thái hiện tại (ARCHITECTURE §8.2), không phải tín hiệu mua/bán.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import pandas as pd

from features import technical as ta

MIN_SESSIONS = 30  # ít hơn → không đủ dữ liệu cho RSI/MACD/Bollinger
PERIODS = {"1 tuần": 5, "1 tháng": 21, "3 tháng": 63, "1 năm": 250}
CROSS_LOOKBACK = 5  # MACD cắt đường tín hiệu trong ngần này phiên → nhắc
MA_CROSS_LOOKBACK = 20  # MA50 cắt MA200
SQUEEZE_WINDOW = 120  # so độ rộng dải Bollinger với ~6 tháng
LOW_LIQUIDITY = 5e9  # GTGD TB 20 phiên dưới mức này → khó giao dịch số lượng lớn (§8.4)
VERY_LOW_LIQUIDITY = 1e9


@dataclass(frozen=True)
class MovingAverage:
    n: int
    value: float
    gap_pct: float  # giá đóng cửa cao hơn (+) / thấp hơn (−) đường TB bao nhiêu %


@dataclass(frozen=True)
class TechnicalSnapshot:
    ticker: str
    date: date
    close: float
    sessions: int
    mas: list[MovingAverage]
    trend: str | None  # TÍCH CỰC / TRUNG TÍNH / TIÊU CỰC; None nếu chưa đủ dữ liệu
    ma_cross: int  # MA50 cắt MA200 trong 20 phiên: +1 lên, −1 xuống, 0 không
    changes: dict[str, float] = field(default_factory=dict)  # "1 tháng" → %
    rsi: float | None = None
    macd: float | None = None
    macd_signal: float | None = None
    macd_strengthening: bool | None = None  # khoảng cách MACD–tín hiệu đang nới rộng
    macd_cross: int = 0
    bb_pct_b: float | None = None
    bb_squeeze: bool = False
    atr: float | None = None
    atr_pct: float | None = None
    avg_value_20: float | None = None
    volume_ratio: float | None = None

    @property
    def volatility(self) -> str | None:
        if self.atr_pct is None:
            return None
        return "THẤP" if self.atr_pct < 2 else ("TRUNG BÌNH" if self.atr_pct < 4 else "CAO")

    @property
    def liquidity(self) -> str | None:
        if self.avg_value_20 is None:
            return None
        if self.avg_value_20 < VERY_LOW_LIQUIDITY:
            return "RẤT THẤP"
        if self.avg_value_20 < LOW_LIQUIDITY:
            return "THẤP"
        return "TRUNG BÌNH" if self.avg_value_20 < 50e9 else "CAO"


def _f(x: object) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def trend_label(close: float, mas: dict[int, float]) -> str | None:
    """Luật: đếm số điều kiện "tăng" thoả mãn trong các điều kiện tính được.

    Điều kiện: giá > MA20, giá > MA50, giá > MA200, MA50 > MA200. Cần ít nhất MA20 và MA50.
    """
    if 20 not in mas or 50 not in mas:
        return None
    checks = [close > mas[20], close > mas[50]]
    if 200 in mas:
        checks += [close > mas[200], mas[50] > mas[200]]
    score = sum(checks) / len(checks)
    if score >= 0.75:
        return "TÍCH CỰC"
    if score <= 0.25:
        return "TIÊU CỰC"
    return "TRUNG TÍNH"


def snapshot(ticker: str, df: pd.DataFrame) -> TechnicalSnapshot | None:
    """Tóm tắt kỹ thuật ở phiên gần nhất; None nếu chưa đủ MIN_SESSIONS phiên."""
    if len(df) < MIN_SESSIONS:
        return None
    df = df.sort_values("date").reset_index(drop=True)
    close = df["close"]
    last = float(close.iloc[-1])

    ma_values: dict[int, float] = {}
    mas = []
    for n in (20, 50, 200):
        v = _f(ta.sma(close, n).iloc[-1])
        if v:
            ma_values[n] = v
            mas.append(MovingAverage(n, v, (last / v - 1) * 100))
    ma_cross = ta.last_cross(ta.sma(close, 50), ta.sma(close, 200), MA_CROSS_LOOKBACK) if 200 in ma_values else 0

    changes = {k: v for k, n in PERIODS.items() if (v := ta.pct_change(close, n)) is not None}

    m = ta.macd(close)
    hist = m["hist"].dropna()
    strengthening = None
    if len(hist) >= 2:
        strengthening = bool(abs(hist.iloc[-1]) > abs(hist.iloc[-2]) and hist.iloc[-1] * hist.iloc[-2] > 0)

    bb = ta.bollinger(close)
    width = bb["width"].dropna().tail(SQUEEZE_WINDOW)
    squeeze = bool(len(width) >= SQUEEZE_WINDOW // 2 and width.iloc[-1] <= width.quantile(0.1))

    atr = _f(ta.atr(df).iloc[-1])
    value20 = df["value"].tail(20) if "value" in df.columns else pd.Series(dtype=float)
    vol_prev = df["volume"].iloc[-21:-1]
    vol_avg = float(vol_prev.mean()) if len(vol_prev) >= 5 else 0.0

    return TechnicalSnapshot(
        ticker=ticker,
        date=pd.Timestamp(df["date"].iloc[-1]).date(),
        close=last,
        sessions=len(df),
        mas=mas,
        trend=trend_label(last, ma_values),
        ma_cross=ma_cross,
        changes=changes,
        rsi=_f(ta.rsi(close).iloc[-1]),
        macd=_f(m["macd"].iloc[-1]),
        macd_signal=_f(m["signal"].iloc[-1]),
        macd_strengthening=strengthening,
        macd_cross=ta.last_cross(m["macd"], m["signal"], CROSS_LOOKBACK),
        bb_pct_b=_f(bb["pct_b"].iloc[-1]),
        bb_squeeze=squeeze,
        atr=atr,
        atr_pct=atr / last * 100 if atr and last else None,
        avg_value_20=_f(value20.mean()) if len(value20) else None,
        volume_ratio=float(df["volume"].iloc[-1]) / vol_avg if vol_avg > 0 else None,
    )
