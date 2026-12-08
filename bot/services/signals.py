"""Dấu hiệu thống kê đã kiểm chứng (GĐ 7, `ml/research`) cho /kiemtra và /tongquan. Không import telegram.

Mỗi dấu hiệu: mã nằm trong **20% xấu nhất** của nhóm mã đủ thanh khoản (GTGD TB 20 phiên ≥ 5 tỷ) theo một chỉ số
mà lịch sử cho thấy nhóm này có lợi suất tháng sau kém hơn rõ rệt so với phần còn lại. Thứ hạng tính sẵn mỗi ngày
trong task `build_market` (features/market.py, cột `bad_pct_*`).

Bằng chứng (lợi suất TB 21 phiên, nhóm 20% xấu nhất so với TB 4 nhóm còn lại) lấy từ báo cáo nghiên cứu
08/12/2026 (`reports/research/{yếu tố}/`), dữ liệu trước holdout. Đây là thống kê của **cả nhóm** — từng mã
riêng lẻ vẫn có thể đi ngược. Khi chạy lại nghiên cứu, cập nhật số ở đây.

Mã ngoài nhóm nghiên cứu (thanh khoản thấp, mới niêm yết) → không đánh giá: kết quả nghiên cứu không áp dụng.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

WORST_PCT = 80.0  # thuộc 20% xấu nhất


@dataclass(frozen=True)
class Signal:
    key: str  # cột chỉ số trong features/market/tickers.parquet
    factor: str  # yếu tố trong ml/research/factors.py
    label: str  # mô tả ngắn: "dao động thuộc nhóm 20% mạnh nhất"
    meaning: str  # giải thích cho người mới — một câu hoàn chỉnh, viết hoa đầu câu
    worst: float  # lợi suất TB/tháng của nhóm 20% xấu nhất (%)
    rest: float  # TB 4 nhóm còn lại (%)
    period: str

    @property
    def gap(self) -> float:
        return self.rest - self.worst

    def evidence(self) -> str:
        w = f"{self.worst:+.1f}".replace(".", ",")
        r = f"{self.rest:+.1f}".replace(".", ",")
        return f"Lịch sử {self.period}: nhóm này TB {w}%/tháng, các mã còn lại {r}%/tháng"


# Thứ tự: chênh lệch lịch sử lớn nhất trước
SIGNALS: tuple[Signal, ...] = (
    Signal(
        "vol60",
        "low_vol",
        "dao động 3 tháng thuộc nhóm 20% mạnh nhất",
        "Mã biến động rất mạnh hay được kỳ vọng “ăn đậm”, nhưng trung bình lại kém hơn",
        -1.53,
        0.84,
        "2013–2026",
    ),
    Signal(
        "dist_52w_high",
        "dist_52w_high",
        "giá thuộc nhóm 20% xa đỉnh 52 tuần nhất",
        "Mã đã giảm sâu so với đỉnh 1 năm thường tiếp tục yếu: “giá đã rẻ” chưa chắc là đáy",
        -0.84,
        0.79,
        "2013–2026",
    ),
    Signal(
        "ep",
        "ep",
        "E/P thuộc nhóm 20% thấp nhất (đắt so với lợi nhuận, hoặc đang lỗ)",
        "Giá đang phản ánh kỳ vọng rất cao so với lợi nhuận thực tế",
        0.18,
        1.32,
        "2019–2026",
    ),
    Signal(
        "value_surge",
        "value_surge",
        "giá trị giao dịch 20 phiên tăng vọt, thuộc nhóm 20% mạnh nhất so với 6 tháng",
        "Mã đang được chú ý quá mức; sau giai đoạn sôi động, giá thường kém hơn",
        -0.46,
        0.60,
        "2013–2026",
    ),
    Signal(
        "max_ret_1m",
        "max_ret_1m",
        "có phiên tăng mạnh nhất tháng qua thuộc nhóm 20% cao nhất",
        "Mã vừa có phiên tăng rất mạnh (thường do đầu cơ, kịch trần) trung bình tháng sau kém hơn",
        -0.42,
        0.57,
        "2013–2026",
    ),
)
BY_KEY = {s.key: s for s in SIGNALS}


@dataclass(frozen=True)
class Assessment:
    applicable: bool  # mã thuộc nhóm đã nghiên cứu
    flagged: list[Signal]
    checked: int  # số dấu hiệu tính được cho mã


def _pct(row: dict, key: str) -> float | None:
    v = row.get(f"bad_pct_{key}")
    return float(v) if v is not None and pd.notna(v) else None


def assess(row: dict | None) -> Assessment:
    """`row`: dòng của mã trong features/market/tickers.parquet."""
    if not row or not bool(row.get("signal_universe")):
        return Assessment(False, [], 0)
    pcts = {s.key: _pct(row, s.key) for s in SIGNALS}
    flagged = [s for s in SIGNALS if (p := pcts[s.key]) is not None and p >= WORST_PCT]
    return Assessment(True, flagged, sum(p is not None for p in pcts.values()))
