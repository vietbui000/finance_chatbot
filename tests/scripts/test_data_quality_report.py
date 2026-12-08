from datetime import date

import numpy as np
import pandas as pd

from core import calendar, paths
from core.storage import LocalStorage
from pipelines import corporate_actions as CA
from scripts import data_quality_report as Q


def prices(days, close=20_000.0, volume=100_000.0):  # 2 tỷ/phiên: thanh khoản
    n = len(days)
    c = np.full(n, close)
    return pd.DataFrame(
        {"date": pd.to_datetime(days), "open": c, "high": c, "low": c, "close": c, "volume": np.full(n, volume)}
    )


def test_missing_runs_split_by_length():
    exp = calendar.trading_days(date(2025, 3, 3), date(2025, 3, 28))
    have = [d for d in exp if d not in (exp[2],) and not (5 <= exp.index(d) <= 12)]
    runs = Q.missing_runs(have, exp)
    assert runs == [[exp[2]], exp[5:13]]


def test_clean_series_has_no_problems():
    days = calendar.trading_days(date(2025, 3, 3), date(2025, 4, 30))
    row = Q.check_prices("AAA", prices(days), None, days[-1])
    assert row["problems"] == ""
    assert row["missing"] == 0 and row["halts"] == 0 and row["stale_sessions"] == 0


def test_flags_missing_halt_offday_duplicate_bad_price_and_stale():
    days = calendar.trading_days(date(2025, 3, 3), date(2025, 6, 30))
    keep = [d for i, d in enumerate(days) if i != 4 and not (20 <= i < 30)]
    df = prices(keep + [date(2025, 3, 8), keep[0]])  # thứ Bảy + một ngày trùng
    df.loc[1, "close"] = 0
    df = df.sort_values("date").reset_index(drop=True)
    last_day = calendar.add_trading_days(days[-1], 15)
    row = Q.check_prices("AAA", df, None, last_day)
    assert row["missing"] == 1 and row["missing_days"] == days[4].isoformat()
    assert row["halts"] == 1 and row["halt_sessions"] == 10
    assert row["off_days"] == 1 and row["duplicates"] == 1
    assert row["bad_price"] == 1
    assert row["stale_sessions"] == 15
    for word in ("thiếu 1 phiên đáng ngờ", "ngày nghỉ", "trùng", "giá lỗi", "ngừng cập nhật 15 phiên"):
        assert word in row["problems"]


def test_uses_unadjusted_prices_when_available():
    days = calendar.trading_days(date(2025, 3, 3), date(2025, 3, 14))
    df = prices(days)
    unadj = pd.DataFrame(
        {
            "date": pd.to_datetime(days),
            "close": [20_000.0] * 9 + [30_000.0],
            "verified": [True] * 8 + [False, True],
            "ceiling": [21_400.0] * 10,
            "floor": [18_600.0] * 10,
            "ref": [20_000.0] * 10,
            "at_ceiling": [False] * 10,
            "at_floor": [False] * 10,
        }
    )
    row = Q.check_prices("AAA", df, unadj, days[-1])
    assert row["verified_share"] == 0.9 and row["outside_band"] == 1
    assert "jumps_over_50pct" not in row
    assert "kiểm chứng 90%" in row["problems"] and "1 phiên vượt biên độ" in row["problems"]


def test_build_and_summary(tmp_path):
    st = LocalStorage(tmp_path)
    days = calendar.trading_days(date(2025, 3, 3), date(2025, 3, 28))
    st.write_parquet(paths.price_processed("AAA"), prices(days))
    st.write_parquet(paths.price_processed("BBB"), prices(days[:5] + days[6:]))
    rep = Q.build(["AAA", "BBB", "CCC"], st, last_day=days[-1])
    assert rep["ticker"].tolist()[0] in ("BBB", "CCC")  # có vấn đề xếp trước
    assert rep.set_index("ticker").loc["AAA", "n_problems"] == 0
    md = Q.summary_md(rep, date(2025, 3, 28))
    assert "Số mã: **3**" in md and "BBB" in md and "Thiếu phiên đáng ngờ: 1 phiên ở 1 mã" in md


def test_gaps_in_illiquid_stock_or_around_exchange_move_are_not_problems():
    days = calendar.trading_days(date(2025, 3, 3), date(2025, 4, 30))
    illiquid = prices([d for i, d in enumerate(days) if i != 25], volume=100.0)  # 2 triệu đồng/phiên
    row = Q.check_prices("AAA", illiquid, None, days[-1])
    assert row["missing"] == 0 and row["no_trade_gaps"] == 1 and row["problems"] == ""

    liquid = prices([d for i, d in enumerate(days) if i not in (25, 26)])
    move = pd.DataFrame([{"kind": CA.MOVE, "ex_date": pd.Timestamp(days[28])}])
    row = Q.check_prices("AAA", liquid, None, days[-1], move)
    assert row["missing"] == 0 and row["transfer_gaps"] == 2 and row["problems"] == ""


def test_gaps_of_friday_only_restricted_stock_are_not_problems():
    days = calendar.trading_days(date(2025, 3, 3), date(2025, 6, 30))
    fridays = [d for d in days if d.weekday() == 4]
    row = Q.check_prices("AAA", prices(fridays), None, fridays[-1])
    assert row["missing"] == 0 and row["restricted_gaps"] > 0 and row["problems"] == ""


def test_delisted_ticker_is_not_flagged_as_stale():
    days = calendar.trading_days(date(2024, 3, 1), date(2024, 6, 28))
    last_day = date(2026, 12, 4)
    listed = Q.check_prices("AAA", prices(days), None, last_day)
    gone = Q.check_prices("ROS", prices(days), None, last_day, listed=False)
    assert listed["stale_sessions"] > 500 and "ngừng cập nhật" in listed["problems"]
    assert gone["stale_sessions"] == 0 and gone["delisted"] and gone["problems"] == ""
