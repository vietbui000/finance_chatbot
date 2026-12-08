"""Event study (ml/event/event_study.py) — dữ liệu giả có tác động biết trước (PROJECT_PLAN GĐ 8: sai số < 0,1%)."""

import numpy as np
import pandas as pd
import pytest

from ml.event import event_study as ES

CAL = pd.bdate_range("2024-01-01", periods=400)


def _market(betas, noise=0.0, planted=None, seed=0, value=None, limit=None, delist=None):
    """r_mã = β·r_VNI + nhiễu + tác động cài sẵn. `planted`: {(mã, chỉ số phiên): lợi suất bất thường}."""
    rng = np.random.default_rng(seed)
    m = rng.normal(0, 0.01, len(CAL))
    m[0] = 0
    idx = pd.Series(1000 * np.cumprod(1 + m), index=CAL)
    cols = {}
    for k, b in enumerate(betas):
        t = f"S{k:02d}"
        r = b * m + rng.normal(0, noise, len(CAL)) * (noise > 0)
        for (tk, i), ar in (planted or {}).items():
            if tk == t:
                r[i] += ar
        r[0] = 0
        cols[t] = 20 * np.cumprod(1 + r)
    close = pd.DataFrame(cols, index=CAL)
    if delist:
        for t, i in delist.items():
            close.loc[CAL[i:], t] = np.nan
    return ES.Market(CAL, close, idx, value, limit)


def _at(i, hour=10, minute=0):
    return pd.Timestamp(CAL[i]) + pd.Timedelta(hours=hour, minutes=minute)


def test_day_zero_uses_session_calendar_and_cutoff():
    cal = CAL.drop(pd.Timestamp("2024-01-02"))  # ngày nghỉ
    ts = pd.Series(
        pd.to_datetime(
            [
                "2024-01-03 10:00",  # trong phiên → chính ngày đó
                "2024-01-03 14:44",
                "2024-01-03 14:45",  # hết ATC → phiên sau
                "2024-01-06 09:00",  # thứ 7 → thứ 2
                "2024-01-01 15:00",  # sau giờ, hôm sau nghỉ → 03/01
                "2030-01-01 10:00",  # ngoài lịch
            ]
        )
    )
    want = ["2024-01-03", "2024-01-03", "2024-01-04", "2024-01-08", "2024-01-03", None]
    got = ES.day_zero(ts, cal)
    assert got.iloc[:5].tolist() == [pd.Timestamp(x) for x in want[:5]] and pd.isna(got.iloc[5])
    aware = ES.day_zero(ts.dt.tz_localize("Asia/Ho_Chi_Minh").dt.tz_convert("UTC"), cal)  # giờ UTC → đổi về VN
    assert aware.iloc[:5].tolist() == got.iloc[:5].tolist()


def test_exact_car_without_noise():
    mkt = _market([1.3], planted={("S00", 200): 0.05, ("S00", 201): 0.02, ("S00", 197): 0.01})
    ev = ES.study(pd.DataFrame({"ticker": ["S00"], "published_at": [_at(200)]}), mkt)
    e = ev.iloc[0]
    assert e["day0"] == CAL[200] and e["beta"] == pytest.approx(1.3, abs=1e-9)
    assert e["car_0_0"] == pytest.approx(0.05, abs=1e-12)
    assert e["car_0_1"] == pytest.approx(0.07, abs=1e-12)
    assert e["car_0_5"] == pytest.approx(0.07, abs=1e-12)
    assert e["car_m5_m1"] == pytest.approx(0.01, abs=1e-12)  # giá chạy trước tin
    assert pd.isna(e["z_0_0"])  # σ = 0: không chuẩn hoá được
    assert e["est_n"] == ES.EST_LEN and e["n_same_day"] == 1


def test_mean_error_below_one_tenth_percent():
    rng = np.random.default_rng(1)
    betas = rng.uniform(0.5, 1.5, 40)
    planted, rows = {}, []
    for k in range(40):
        for i in range(140, 380, 10):  # 24 tin/mã → 960 tin
            planted[(f"S{k:02d}", i)] = 0.03
            rows.append({"ticker": f"S{k:02d}", "published_at": _at(i, 9, 30)})
    mkt = _market(betas, noise=0.01, planted=planted, seed=2)
    ev = ES.study(pd.DataFrame(rows), mkt)
    assert ev["car_0_0"].notna().sum() == len(rows)
    assert abs(ev["car_0_0"].mean() - 0.03) < 0.001
    assert abs(ev["car_m5_m1"].mean()) < 0.002  # không cài gì trong 5 phiên trước tin
    assert ev["z_0_0"].mean() > 2  # tác động 3% ≈ 3σ
    by = ev.groupby("ticker")["beta"].mean()
    assert np.abs(by.to_numpy() - betas).mean() < 0.07  # sai số chuẩn của β (120 phiên, nhiễu 1%) ≈ 0,09


def test_missing_data_and_flags():
    value = pd.DataFrame(10e9, index=CAL, columns=["S00", "S01"])
    value.iloc[250, 0] = 30e9  # GTGD ngày 0 gấp 3
    limit = pd.DataFrame(False, index=CAL, columns=["S00", "S01"])
    limit.iloc[252, 0] = True  # chạm trần ở ngày +2
    mkt = _market([1.0, 1.0], noise=0.01, value=value, limit=limit, delist={"S01": 255})
    ev = ES.study(
        pd.DataFrame(
            {
                "ticker": ["S00", "S00", "S01", "XXX", "S00"],
                "published_at": [_at(250), _at(250, 11), _at(250), _at(250), _at(30)],
            }
        ),
        mkt,
    )
    assert ev["abn_value"].iloc[0] == pytest.approx(3.0)
    assert bool(ev["truncated"].iloc[0]) and not bool(ev["truncated"].iloc[2])
    assert ev["n_same_day"].tolist()[:3] == [2, 2, 1]
    assert pd.notna(ev["car_0_3"].iloc[2]) and pd.isna(ev["car_0_5"].iloc[2])  # huỷ niêm yết sau phiên +4
    assert ev.iloc[3][["beta", "car_0_0", "abn_value"]].isna().all() and pd.isna(ev["truncated"].iloc[3])  # không có mã
    assert pd.isna(ev["beta"].iloc[4]) and pd.isna(ev["car_0_0"].iloc[4])  # chưa đủ lịch sử ước lượng
    late = ES.study(pd.DataFrame({"ticker": ["S00"], "published_at": [_at(395)]}), mkt)
    assert pd.notna(late["car_0_3"].iloc[0]) and pd.isna(late["car_0_5"].iloc[0])  # chưa đủ phiên sau tin


def test_market_from_panel():
    dates = CAL[:5]
    panel = pd.DataFrame(
        {
            "date": list(dates) * 2,
            "ticker": ["AAA"] * 5 + ["BBB"] * 5,
            "close": [10.0, 11, 12, 13, 14] + [5.0, 5, np.nan, 5, 5],
            "value": 1e9,
            "at_ceiling": [False, True, False, False, False] * 2,
            "at_floor": pd.array([None] * 10, dtype="boolean"),
        }
    )
    mkt = ES.Market.from_panel(panel, pd.Series(1000.0, index=dates), cal=dates)
    assert mkt.close.shape == (5, 2) and pd.isna(mkt.close.loc[dates[2], "BBB"])
    assert mkt.limit["AAA"].tolist() == [False, True, False, False, False]
    assert ES.window_name(-5, -1) == "m5_m1" and ES.window_name(0, 20) == "0_20"
