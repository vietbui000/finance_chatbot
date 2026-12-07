"""Lịch giao dịch & giờ phiên (giờ Việt Nam).

- Ngày giao dịch = thứ 2–6, trừ ngày nghỉ trong `config/holidays.yaml`.
- Ngày nghỉ trong quá khứ sẽ được sinh tự động từ lịch sử VN-Index (GĐ 1);
  ngày nghỉ tương lai điền tay theo thông báo của HOSE.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from core.config import ROOT_DIR

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
HOLIDAYS_FILE = ROOT_DIR / "config" / "holidays.yaml"


class Phase(StrEnum):
    PRE_OPEN = "pre_open"  # trước 9:00
    ATO = "ato"  # 9:00–9:15
    CONTINUOUS_AM = "continuous_am"  # 9:15–11:30
    LUNCH = "lunch"  # 11:30–13:00
    CONTINUOUS_PM = "continuous_pm"  # 13:00–14:30
    ATC = "atc"  # 14:30–14:45
    PUT_THROUGH = "put_through"  # 14:45–15:00, chỉ giao dịch thoả thuận
    CLOSED = "closed"  # sau 15:00 hoặc ngày nghỉ


# (giờ bắt đầu, phase) — mỗi phase kéo dài tới mốc kế tiếp
_SCHEDULE: list[tuple[time, Phase]] = [
    (time(0, 0), Phase.PRE_OPEN),
    (time(9, 0), Phase.ATO),
    (time(9, 15), Phase.CONTINUOUS_AM),
    (time(11, 30), Phase.LUNCH),
    (time(13, 0), Phase.CONTINUOUS_PM),
    (time(14, 30), Phase.ATC),
    (time(14, 45), Phase.PUT_THROUGH),
    (time(15, 0), Phase.CLOSED),
]
MARKET_CLOSE = time(14, 45)  # hết ATC: tin công bố từ mốc này tính cho phiên sau
MATCHING_PHASES = {Phase.ATO, Phase.CONTINUOUS_AM, Phase.CONTINUOUS_PM, Phase.ATC}


@lru_cache(maxsize=4)
def load_holidays(path: Path = HOLIDAYS_FILE) -> frozenset[date]:
    if not Path(path).exists():
        return frozenset()
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    out: set[date] = set()
    for _year, days in data.items():
        for d in days or []:
            out.add(d if isinstance(d, date) else date.fromisoformat(str(d)))
    return frozenset(out)


def now() -> datetime:
    return datetime.now(TZ)


def to_vn(dt: datetime) -> datetime:
    """Chuyển về giờ Việt Nam. Datetime không có múi giờ được coi là giờ Việt Nam."""
    return dt.replace(tzinfo=TZ) if dt.tzinfo is None else dt.astimezone(TZ)


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in load_holidays()


def next_trading_day(d: date) -> date:
    """Ngày giao dịch đầu tiên SAU ngày d."""
    d += timedelta(days=1)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


def prev_trading_day(d: date) -> date:
    """Ngày giao dịch gần nhất TRƯỚC ngày d."""
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def trading_days(start: date, end: date) -> list[date]:
    """Các ngày giao dịch trong [start, end]."""
    out, d = [], start
    while d <= end:
        if is_trading_day(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def add_trading_days(d: date, n: int) -> date:
    """Dịch n ngày giao dịch (n âm = lùi). d không cần là ngày giao dịch."""
    step = next_trading_day if n >= 0 else prev_trading_day
    for _ in range(abs(n)):
        d = step(d)
    return d


def phase(dt: datetime | None = None) -> Phase:
    dt = to_vn(dt or now())
    if not is_trading_day(dt.date()):
        return Phase.CLOSED
    current = Phase.CLOSED
    for start, ph in _SCHEDULE:
        if dt.time() >= start:
            current = ph
    return current


def is_matching(dt: datetime | None = None) -> bool:
    """Đang trong giờ khớp lệnh (ATO, liên tục, ATC)."""
    return phase(dt) in MATCHING_PHASES


def event_day(published_at: datetime) -> date:
    """Phiên đầu tiên thị trường phản ứng được với tin (ngày 0 của event study).

    Tin công bố trong ngày giao dịch trước 14:45 → chính ngày đó; sau 14:45 hoặc
    vào ngày nghỉ → phiên giao dịch kế tiếp.
    """
    dt = to_vn(published_at)
    d = dt.date()
    if is_trading_day(d) and dt.time() < MARKET_CLOSE:
        return d
    return next_trading_day(d)
