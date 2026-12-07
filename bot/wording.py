"""Câu chữ chuẩn và kiểm tra từ cấm (ARCHITECTURE §10.1).

Bot cung cấp thông tin thống kê, không khuyến nghị đầu tư. Mọi tin nhắn
gửi đi nên qua `check()` trong test để chắc không lọt từ cấm.
"""

from __future__ import annotations

import re

DISCLAIMER = "ℹ️ Thông tin thống kê để tham khảo, không phải khuyến nghị đầu tư."

FORBIDDEN = [
    "nên mua",
    "nên bán",
    "mua vào",
    "bán ra",
    "điểm mua",
    "điểm bán",
    "chắc chắn tăng",
    "chắc chắn giảm",
    "cam kết",
    "khuyến nghị mua",
    "khuyến nghị bán",
    "lãi chắc",
]

_PATTERNS = [re.compile(rf"(?<!\w){re.escape(w)}(?!\w)", re.IGNORECASE) for w in FORBIDDEN]


def check(text: str) -> list[str]:
    """Danh sách từ cấm xuất hiện trong `text` (rỗng = ổn)."""
    return [w for w, p in zip(FORBIDDEN, _PATTERNS, strict=True) if p.search(text)]
