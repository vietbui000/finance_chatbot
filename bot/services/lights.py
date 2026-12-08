"""Luật "đèn giao thông" của thẻ /tongquan (ARCHITECTURE §8.2) — bảng luật cố định, mỗi điều kiện kèm câu giải thích.

Đèn tóm tắt **trạng thái hiện tại**, không phải tín hiệu mua/bán.

XU HƯỚNG — đếm điều kiện "tích cực" trong các điều kiện tính được (cần ≥ 3):
| Điều kiện                        | Tích cực khi                                  |
|----------------------------------|-----------------------------------------------|
| Giá so với MA50                  | giá > MA50                                    |
| Giá so với MA200                 | giá > MA200                                   |
| MA50 so với MA200                | MA50 > MA200                                  |
| Lợi suất 3 tháng                 | > 0                                           |
| Sức mạnh tương đối 3 tháng       | mạnh hơn ≥ 60% số mã (tiêu cực khi ≤ 40%)      |
Tỉ lệ tích cực ≥ 70% → TÍCH CỰC; ≤ 30% → TIÊU CỰC; còn lại TRUNG TÍNH.
Thứ hạng 40–60% không tính là tích cực hay tiêu cực (bỏ khỏi mẫu số).

RỦI RO — cộng điểm (≥ 3 → CAO, 1–2 → TRUNG BÌNH, 0 → THẤP):
| Yếu tố                                   | +2                  | +1                  |
|------------------------------------------|---------------------|---------------------|
| Dao động ngày (20 phiên)                 | ≥ 3,5%              | ≥ 2,5%              |
| Sụt giảm lớn nhất 1 năm                  | ≤ −50%              | ≤ −30%              |
| GTGD trung bình 20 phiên                 | < 1 tỷ              | < 5 tỷ              |
| Tin diện cảnh báo/kiểm soát (90 ngày)    | có                  |                     |
| Lịch sử giá                              |                     | < 1 năm             |
"""

from __future__ import annotations

import math
from dataclasses import dataclass

POSITIVE, NEUTRAL, NEGATIVE = "TÍCH CỰC", "TRUNG TÍNH", "TIÊU CỰC"
LOW, MEDIUM, HIGH = "THẤP", "TRUNG BÌNH", "CAO"
TREND_ICON = {POSITIVE: "🟢", NEUTRAL: "🟡", NEGATIVE: "🔴"}
RISK_ICON = {LOW: "🟢", MEDIUM: "🟡", HIGH: "🔴"}

RANK_STRONG, RANK_WEAK = 60.0, 40.0
VOL_HIGH, VOL_MID = 3.5, 2.5
DD_HIGH, DD_MID = -50.0, -30.0
VALUE_VERY_LOW, VALUE_LOW = 1e9, 5e9
MIN_TREND_CHECKS = 3


def _ok(x) -> bool:
    return x is not None and not (isinstance(x, float) and math.isnan(x))


@dataclass(frozen=True)
class Check:
    name: str
    positive: bool
    text: str


@dataclass(frozen=True)
class Light:
    label: str | None  # None: chưa đủ dữ liệu
    reasons: list[str]

    @property
    def icon(self) -> str:
        return {**TREND_ICON, **RISK_ICON}.get(self.label or "", "⚪")


def trend_checks(
    close: float | None,
    ma50: float | None,
    ma200: float | None,
    ret_3m: float | None,
    rank_3m: float | None,
) -> list[Check]:
    out = []
    if _ok(close) and _ok(ma50):
        out.append(Check("ma50", close > ma50, "giá trên MA50" if close > ma50 else "giá dưới MA50"))
    if _ok(close) and _ok(ma200):
        out.append(Check("ma200", close > ma200, "giá trên MA200" if close > ma200 else "giá dưới MA200"))
    if _ok(ma50) and _ok(ma200):
        out.append(Check("cross", ma50 > ma200, "MA50 trên MA200" if ma50 > ma200 else "MA50 dưới MA200"))
    if _ok(ret_3m):
        out.append(Check("ret_3m", ret_3m > 0, f"{'tăng' if ret_3m > 0 else 'giảm'} {abs(ret_3m):.0f}% trong 3 tháng"))
    if _ok(rank_3m) and (rank_3m >= RANK_STRONG or rank_3m <= RANK_WEAK):
        out.append(Check("rank", rank_3m >= RANK_STRONG, f"mạnh hơn {rank_3m:.0f}% số mã"))
    return out


def trend_light(checks: list[Check]) -> Light:
    if len(checks) < MIN_TREND_CHECKS:
        return Light(None, [c.text for c in checks])
    score = sum(c.positive for c in checks) / len(checks)
    label = POSITIVE if score >= 0.7 else NEGATIVE if score <= 0.3 else NEUTRAL
    return Light(label, [c.text for c in checks])


@dataclass(frozen=True)
class RiskFactor:
    points: int
    text: str


def risk_factors(
    vol20: float | None,
    max_drawdown_1y: float | None,
    avg_value_20: float | None,
    trading_status_news: bool = False,
    sessions: int | None = None,
) -> list[RiskFactor]:
    """Các yếu tố làm tăng rủi ro (chỉ liệt kê yếu tố có điểm > 0)."""
    out = []
    if _ok(vol20) and vol20 >= VOL_MID:
        out.append(RiskFactor(2 if vol20 >= VOL_HIGH else 1, f"dao động mạnh ±{vol20:.1f}%/ngày"))
    if _ok(max_drawdown_1y) and max_drawdown_1y <= DD_MID:
        pts = 2 if max_drawdown_1y <= DD_HIGH else 1
        out.append(RiskFactor(pts, f"từng giảm {abs(max_drawdown_1y):.0f}% từ đỉnh trong 1 năm"))
    if _ok(avg_value_20) and avg_value_20 < VALUE_LOW:
        pts = 2 if avg_value_20 < VALUE_VERY_LOW else 1
        out.append(RiskFactor(pts, f"thanh khoản thấp (~{avg_value_20 / 1e9:.1f} tỷ/phiên), khó bán nhanh"))
    if trading_status_news:
        out.append(RiskFactor(2, "có tin về diện cảnh báo/kiểm soát/hạn chế giao dịch trong 90 ngày"))
    if sessions is not None and sessions < 252:
        out.append(RiskFactor(1, f"mới có {sessions} phiên giao dịch, ít lịch sử để đánh giá"))
    return out


def risk_light(factors: list[RiskFactor], has_data: bool = True) -> Light:
    if not has_data:
        return Light(None, [])
    pts = sum(f.points for f in factors)
    label = HIGH if pts >= 3 else MEDIUM if pts >= 1 else LOW
    return Light(label, [f.text for f in factors])
