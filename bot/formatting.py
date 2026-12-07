"""Định dạng số, ngày theo kiểu Việt Nam: 96.500 · +1,25% · 05/12/2026."""

from __future__ import annotations

import math
from datetime import date


def _vn(s: str) -> str:
    """Đổi dấu kiểu Mỹ (1,234.5) sang kiểu Việt (1.234,5)."""
    return s.replace(",", "_").replace(".", ",").replace("_", ".")


def number(x: float, decimals: int = 0) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "—"
    return _vn(f"{x:,.{decimals}f}")


def price(x: float) -> str:
    """Giá cổ phiếu (đồng), không lẻ: 96.500."""
    return number(x, 0)


def signed(x: float, decimals: int = 0) -> str:
    s = number(abs(x), decimals)
    return f"+{s}" if x > 0 else (f"-{s}" if x < 0 else s)


def pct(x: float, decimals: int = 2) -> str:
    """x là phần trăm (1.25 → +1,25%)."""
    return signed(x, decimals) + "%"


def arrow(x: float) -> str:
    return "🟢▲" if x > 0 else ("🔴▼" if x < 0 else "🟡■")


def volume(x: float) -> str:
    """Khối lượng cổ phiếu: 2,35 triệu cp · 850.000 cp."""
    if x >= 1e6:
        return f"{number(x / 1e6, 2)} triệu cp"
    return f"{number(x)} cp"


def money(x: float) -> str:
    """Giá trị (đồng): 226 tỷ đồng · 850 triệu đồng · -1,2 tỷ đồng (lỗ)."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "—"
    if x < 0:
        return "-" + money(-x)
    if x >= 1e12:
        return f"{number(x / 1e12, 2)} nghìn tỷ đồng"
    if x >= 1e9:
        return f"{number(x / 1e9, 1 if x < 1e11 else 0)} tỷ đồng"
    if x >= 1e6:
        return f"{number(x / 1e6)} triệu đồng"
    return f"{number(x / 1e3)} nghìn đồng"


def day(d: date) -> str:
    return d.strftime("%d/%m/%Y")
