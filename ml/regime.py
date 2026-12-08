"""Trạng thái thị trường hằng ngày (ARCHITECTURE §9.3) — bản luật cố định, giải thích được.

Đầu vào mỗi ngày: VN-Index (giá, MA50, MA200), dao động 20 phiên (%/ngày) và vị trí của nó so với 3 năm trước đó,
độ rộng thị trường (% mã trên MA50). Luật theo thứ tự, luật đầu tiên khớp thắng:

| Trạng thái      | Điều kiện                                                                 |
|-----------------|---------------------------------------------------------------------------|
| BIẾN ĐỘNG MẠNH  | dao động 20 phiên ≥ phân vị 90% của 3 năm trước                            |
| TĂNG            | giá > MA50 > MA200 và độ rộng ≥ 50%                                        |
| GIẢM            | giá < MA50 < MA200 và độ rộng ≤ 50%                                        |
| ĐI NGANG        | còn lại                                                                   |
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import pandas as pd

UP, DOWN, SIDEWAYS, VOLATILE = "TĂNG", "GIẢM", "ĐI NGANG", "BIẾN ĐỘNG MẠNH"
VOL_QUANTILE = 0.90
VOL_HISTORY = 756  # 3 năm
BREADTH_SPLIT = 50.0


@dataclass(frozen=True)
class Regime:
    label: str
    reason: str


def _ok(*xs) -> bool:
    return all(x is not None and not (isinstance(x, float) and math.isnan(x)) for x in xs)


def classify(close: float, ma50: float, ma200: float, breadth: float | None, vol_pct: float | None) -> Regime:
    """`breadth`: % mã trên MA50; `vol_pct`: thứ hạng phần trăm (0–1) của dao động 20 phiên so với 3 năm trước."""
    if _ok(vol_pct) and vol_pct >= VOL_QUANTILE:
        return Regime(VOLATILE, f"dao động 20 phiên cao hơn {vol_pct:.0%} số ngày trong 3 năm qua")
    if not _ok(close, ma50, ma200):
        return Regime(SIDEWAYS, "chưa đủ dữ liệu đường trung bình")
    b = f", {breadth:.0f}% số mã trên MA50" if _ok(breadth) else ""
    if close > ma50 > ma200 and (not _ok(breadth) or breadth >= BREADTH_SPLIT):
        return Regime(UP, f"VN-Index trên MA50 và MA50 trên MA200{b}")
    if close < ma50 < ma200 and (not _ok(breadth) or breadth <= BREADTH_SPLIT):
        return Regime(DOWN, f"VN-Index dưới MA50 và MA50 dưới MA200{b}")
    return Regime(SIDEWAYS, f"tín hiệu xu hướng trái chiều{b}")


def vol_rank(vol20: pd.Series, history: int = VOL_HISTORY) -> pd.Series:
    """Thứ hạng phần trăm của dao động mỗi ngày so với `history` ngày *trước* đó (không nhìn trước)."""
    out = []
    v = vol20.to_numpy()
    for i in range(len(v)):
        past = v[max(0, i - history) : i]
        past = past[~pd.isna(past)]
        out.append(float((past <= v[i]).mean()) if len(past) >= 250 and not pd.isna(v[i]) else float("nan"))
    return pd.Series(out, index=vol20.index)


def annotate(market: pd.DataFrame) -> pd.DataFrame:
    """Thêm cột vol_rank, regime, regime_reason cho bảng thị trường (close, ma50, ma200, vol20, breadth)."""
    out = market.copy()
    out["vol_rank"] = vol_rank(out["vol20"])
    res = [
        classify(r.close, r.ma50, r.ma200, r.breadth, r.vol_rank)
        for r in out[["close", "ma50", "ma200", "breadth", "vol_rank"]].itertuples()
    ]
    out["regime"] = [r.label for r in res]
    out["regime_reason"] = [r.reason for r in res]
    return out
