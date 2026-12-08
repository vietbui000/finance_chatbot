import numpy as np
import pandas as pd
import pytest

from ml.research.fundamentals import asof_wide, known_from, ticker_table

CAL = pd.bdate_range("2019-01-01", "2021-12-31")


def _inc(quarters, profit=10.0, revenue=100.0, gross=30.0, skip=()):
    rows = []
    for y, q in quarters:
        if (y, q) in skip:
            continue
        pe = pd.Period(f"{y}Q{q}").end_time.normalize()
        rows.append(
            {
                "year": y,
                "quarter": q,
                "period_end": pe,
                "published_date": pe + pd.Timedelta(days=30),
                "isa22": profit,
                "isa3": revenue,
                "isa5": gross,
            }
        )
    return pd.DataFrame(rows)


QS = [(y, q) for y in (2018, 2019, 2020) for q in (1, 2, 3, 4)]


def test_ttm_needs_four_consecutive_quarters():
    t = ticker_table("AAA", _inc(QS, skip={(2019, 2)}), None, None, None)
    t = t.set_index(["year", "quarter"])
    assert t.loc[(2018, 4), "ttm_profit"] == 40.0
    assert np.isnan(t.loc[(2019, 3), "ttm_profit"])  # thiếu Q2/2019
    assert np.isnan(t.loc[(2020, 1), "ttm_profit"])
    assert t.loc[(2020, 2), "ttm_profit"] == 40.0
    assert t.loc[(2018, 4), "ttm_gross"] == 120.0
    assert t["ctype"].iloc[0] == "general"


def test_known_date_is_latest_publication_used():
    inc = _inc(QS)
    inc.loc[(inc["year"] == 2019) & (inc["quarter"] == 1), "published_date"] = pd.Timestamp("2019-09-15")
    t = ticker_table("AAA", inc, None, None, None).set_index(["year", "quarter"])
    # Q2/2019 công bố 30/07 nhưng TTM của nó dùng Q1/2019 (công bố muộn 15/09) → chỉ biết từ 15/09
    assert t.loc[(2019, 2), "known_pub"] == pd.Timestamp("2019-09-15")
    kf = known_from(pd.Series([pd.Timestamp("2019-09-13")]), CAL)  # thứ Sáu → thứ Hai
    assert kf.iloc[0] == pd.Timestamp("2019-09-16")


def test_market_cap_inputs_use_unadjusted_price_at_period_end():
    unadj = pd.DataFrame(
        {"date": CAL, "close": np.where(CAL < "2019-05-01", 20.0, 10.0), "adj_close": 10.0}  # chia tách 2:1
    )
    ratio = pd.DataFrame({"year": [2019, 2019], "quarter": [1, 2], "numberOfSharesMktCap": [100.0, 200.0]})
    t = ticker_table("AAA", _inc([(2019, 1), (2019, 2)]), None, ratio, unadj).set_index("quarter")
    assert t.loc[1, "mcap_pe"] == 2000.0 and t.loc[2, "mcap_pe"] == 2000.0  # vốn hoá không đổi qua chia tách
    assert t.loc[1, "adj_pe"] == 10.0


def test_bank_has_no_gross_margin_or_borrowings():
    inc = _inc(QS).assign(isb27=5.0, isb38=50.0)
    bs = pd.DataFrame({"year": [2018], "quarter": [1], "published_date": [pd.Timestamp("2018-05-01")], "bsa78": [1.0]})
    t = ticker_table("VCB", inc, bs, None, None)
    assert t["ctype"].iloc[0] == "bank"
    assert t["ttm_gross"].isna().all() and t["borrowings"].isna().all()
    assert t["ttm_revenue"].dropna().iloc[0] == 200.0  # doanh thu ngân hàng = isb38


def _table(rows):
    return pd.DataFrame(rows, columns=["ticker", "year", "quarter", "known_from", "v"])


def test_asof_uses_latest_quarter_known_and_never_earlier():
    tbl = _table(
        [
            ("AAA", 2019, 1, pd.Timestamp("2019-05-02"), 1.0),
            ("AAA", 2019, 3, pd.Timestamp("2019-11-01"), 3.0),
            ("AAA", 2019, 2, pd.Timestamp("2019-11-15"), 2.0),  # quý cũ công bố muộn → không đè quý 3
        ]
    )
    w = asof_wide(tbl, "v", CAL, pd.Index(["AAA", "BBB"]))
    a = w["AAA"]
    assert a[:"2019-05-01"].isna().all()
    assert a["2019-05-02"] == 1.0 and a["2019-10-31"] == 1.0
    assert a["2019-11-01"] == 3.0 and a["2019-11-20"] == 3.0
    assert w["BBB"].isna().all()
    # không có quý mới sau 200 ngày → bỏ trống
    assert a["2020-05-18"] == 3.0
    assert np.isnan(a["2020-05-20"])


@pytest.mark.parametrize("cut", ["2019-06-30", "2019-11-10"])
def test_asof_is_point_in_time(cut):
    tbl = _table(
        [
            ("AAA", 2019, 1, pd.Timestamp("2019-05-02"), 1.0),
            ("AAA", 2019, 2, pd.Timestamp("2019-08-01"), 2.0),
            ("AAA", 2019, 3, pd.Timestamp("2019-11-01"), 3.0),
        ]
    )
    full = asof_wide(tbl, "v", CAL, pd.Index(["AAA"]))
    part = asof_wide(tbl[tbl["known_from"] <= cut], "v", CAL, pd.Index(["AAA"]))
    pd.testing.assert_frame_equal(full[:cut], part[:cut])
