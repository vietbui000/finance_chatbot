from datetime import date, datetime

import pytest

from core import calendar as cal
from core.calendar import TZ, Phase


@pytest.fixture(autouse=True)
def holidays(monkeypatch):
    # Thứ 4 1/1/2025 nghỉ Tết dương lịch
    monkeypatch.setattr(cal, "load_holidays", lambda *a, **k: frozenset({date(2025, 1, 1)}))


def vn(*args):
    return datetime(*args, tzinfo=TZ)


def test_trading_days():
    assert cal.is_trading_day(date(2024, 12, 31))  # thứ 3
    assert not cal.is_trading_day(date(2025, 1, 1))  # ngày nghỉ
    assert not cal.is_trading_day(date(2025, 1, 4))  # thứ 7
    assert cal.next_trading_day(date(2024, 12, 31)) == date(2025, 1, 2)
    assert cal.next_trading_day(date(2025, 1, 3)) == date(2025, 1, 6)  # qua cuối tuần
    assert cal.prev_trading_day(date(2025, 1, 6)) == date(2025, 1, 3)
    assert cal.trading_days(date(2024, 12, 30), date(2025, 1, 5)) == [
        date(2024, 12, 30),
        date(2024, 12, 31),
        date(2025, 1, 2),
        date(2025, 1, 3),
    ]
    assert cal.add_trading_days(date(2024, 12, 31), 2) == date(2025, 1, 3)
    assert cal.add_trading_days(date(2025, 1, 6), -3) == date(2024, 12, 31)


@pytest.mark.parametrize(
    "hm, expected",
    [
        ((8, 59), Phase.PRE_OPEN),
        ((9, 0), Phase.ATO),
        ((9, 15), Phase.CONTINUOUS_AM),
        ((11, 30), Phase.LUNCH),
        ((13, 0), Phase.CONTINUOUS_PM),
        ((14, 30), Phase.ATC),
        ((14, 45), Phase.PUT_THROUGH),
        ((15, 0), Phase.CLOSED),
    ],
)
def test_phases(hm, expected):
    assert cal.phase(vn(2025, 1, 2, *hm)) == expected


def test_phase_on_holiday_and_timezone():
    assert cal.phase(vn(2025, 1, 1, 10, 0)) == Phase.CLOSED
    # 03:00 UTC = 10:00 giờ VN
    assert cal.phase(datetime.fromisoformat("2025-01-02T03:00:00+00:00")) == Phase.CONTINUOUS_AM
    assert cal.is_matching(vn(2025, 1, 2, 10, 0))
    assert not cal.is_matching(vn(2025, 1, 2, 12, 0))


@pytest.mark.parametrize(
    "published, day0",
    [
        (vn(2025, 1, 2, 8, 0), date(2025, 1, 2)),  # trước phiên → cùng ngày
        (vn(2025, 1, 2, 14, 44), date(2025, 1, 2)),  # trước hết ATC
        (vn(2025, 1, 2, 14, 45), date(2025, 1, 3)),  # sau 14:45 → phiên sau
        (vn(2024, 12, 31, 20, 0), date(2025, 1, 2)),  # tối, hôm sau nghỉ lễ
        (vn(2025, 1, 4, 10, 0), date(2025, 1, 6)),  # thứ 7 → thứ 2
        (datetime(2025, 1, 2, 10, 0), date(2025, 1, 2)),  # không có múi giờ = giờ VN
    ],
)
def test_event_day(published, day0):
    assert cal.event_day(published) == day0
