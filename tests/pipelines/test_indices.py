from datetime import date

import pandas as pd

from core import calendar
from pipelines import indices


def test_derive_holidays_finds_weekday_gaps():
    days = pd.bdate_range("2026-04-27", "2026-05-08")
    sessions = pd.Series(days.drop(pd.to_datetime(["2026-04-30", "2026-05-01"])))
    assert indices.derive_holidays(sessions) == [date(2026, 4, 30), date(2026, 5, 1)]


def test_write_holidays_keeps_manual_future_entries(tmp_path):
    f = tmp_path / "holidays.yaml"
    f.write_text("2027:\n  - 2027-02-05\n2020:\n  - 2020-01-01\n", encoding="utf-8")
    indices.write_holidays([date(2026, 4, 30)], last_session=date(2026, 12, 4), path=f)
    calendar.load_holidays.cache_clear()
    got = calendar.load_holidays(f)
    calendar.load_holidays.cache_clear()
    # 2020-01-01 (quá khứ, không còn trong dữ liệu) bị thay; 2027 điền tay được giữ
    assert got == frozenset({date(2026, 4, 30), date(2027, 2, 5)})
