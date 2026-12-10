"""Thống kê tác động lịch sử theo loại × độ lớn (ml/event/stats.py)."""

import numpy as np
import pandas as pd
import pytest

from ml.event import stats as S


def _events(n: int, **cols) -> pd.DataFrame:
    base = {
        "ticker": [f"T{i % 50}" for i in range(n)],
        "day0": pd.bdate_range("2020-01-01", periods=n),
        "value_20": 2e9,
        "n_same_day": 1,
        "abn_value": 1.5,
        "truncated": pd.array([False] * n, dtype="boolean"),
    }
    for w in S.WINDOWS:
        base[f"car_{w}"] = 0.0
    base.update(cols)
    return pd.DataFrame(base)


def _row(out, **key):
    m = np.ones(len(out), bool)
    for k, v in key.items():
        m &= out[k].to_numpy() == v
    assert m.sum() == 1, key
    return out[m].iloc[0]


def test_sue_buckets_known_car():
    sue = np.repeat([-3.0, 0.0, 3.0], 40)
    car = np.repeat([-0.02, 0.0, 0.03], 40) + np.tile(np.linspace(-0.001, 0.001, 40), 3)
    ev = _events(120, kind="earnings", sue=sue, growth=np.nan, car_0_3=car)
    out = S.compute(ev, None, n_boot=200)
    hi = _row(out, source="structured", kind="earnings", dim="sue", bucket="> 2", liq="all", window="0_3")
    assert hi["n"] == 40 and hi["mean"] == pytest.approx(0.03) and hi["pos"] == 1.0 and hi["enough"]
    assert hi["ci_lo"] < 0.03 < hi["ci_hi"] and hi["ci_hi"] - hi["ci_lo"] < 0.002
    lo = _row(out, source="structured", kind="earnings", dim="sue", bucket="≤ −2", liq="all", window="0_3")
    assert lo["mean"] == pytest.approx(-0.02) and lo["pos"] == 0.0
    allr = _row(out, source="structured", kind="earnings", dim="all", bucket=S.ALL, liq="all", window="0_3")
    assert allr["n"] == 120 and allr["mean"] == pytest.approx(car.mean())
    assert not (out["dim"] == "growth").any()  # growth trống → không có nhóm


def test_sample_filters_liquidity_and_same_day():
    ev = _events(
        60,
        kind="rights",
        ratio=0.5,
        discount=0.2,
        value_20=[5e8] * 10 + [2e9] * 25 + [6e9] * 25,  # 10 mã < 1 tỷ bị bỏ
        n_same_day=[1] * 55 + [2] * 5,  # 5 sự kiện trùng ngày bị bỏ
    )
    out = S.compute(ev, None, n_boot=50)
    k = {"source": "structured", "kind": "rights", "dim": "all", "window": "0_3"}
    assert _row(out, liq="all", **k)["n"] == 45
    assert _row(out, liq="1–5 tỷ", **k)["n"] == 25
    assert _row(out, liq="≥ 5 tỷ", **k)["n"] == 20
    small = _row(out, liq="≥ 5 tỷ", **k)
    assert not small["enough"]  # n < 30 → chưa đủ dữ liệu


def test_earnings_keeps_same_day_and_news_uses_type():
    ev = _events(40, kind="earnings", sue=1.0, growth=0.1, n_same_day=3)
    news = _events(40, news_type="dividend_cash", car_0_3=0.01, n_same_day=[1] * 35 + [2] * 5)
    out = S.compute(ev, news, n_boot=50)
    assert _row(out, source="structured", kind="earnings", dim="all", liq="all", window="0_3")["n"] == 40
    r = _row(out, source="news", kind="dividend_cash", dim="all", liq="all", window="0_3")
    assert r["n"] == 35 and r["mean"] == pytest.approx(0.01)


def test_missing_window_car_excluded_per_window():
    ev = _events(40, kind="esop", car_0_20=[np.nan] * 10 + [0.05] * 30)
    out = S.compute(ev, None, n_boot=50)
    assert _row(out, kind="esop", dim="all", liq="all", window="0_20")["n"] == 30
    assert _row(out, kind="esop", dim="all", liq="all", window="0_3")["n"] == 40


def test_insider_dims():
    ev = _events(
        40,
        kind="insider_trade",
        direction=["sell"] * 20 + ["buy"] * 20,
        stage=["registered"] * 10 + [None] * 10 + ["done"] * 20,
        pct_shares=[0.02] * 20 + [0.0005] * 20,
    )
    out = S.compute(ev, None, n_boot=50)
    w = out[(out["window"] == "0_3") & (out["liq"] == "all")]
    assert set(w.loc[w["dim"] == "dir_stage", "bucket"]) == {"sell/registered", "sell/?", "buy/done"}
    assert w.loc[w["dim"] == "sell_pct", "bucket"].tolist() == ["1–5%"]
    assert w.loc[w["dim"] == "buy_pct", "bucket"].tolist() == ["< 0,1%"]


def test_cluster_bootstrap_wider_when_events_share_day():
    rng = np.random.default_rng(1)
    day_effect = rng.normal(0, 0.03, 20)
    x = np.repeat(day_effect, 50) + rng.normal(0, 0.01, 1000)  # 20 ngày × 50 sự kiện tương quan trong ngày
    days = np.repeat(np.arange(20), 50)
    lo_c, hi_c = S.cluster_ci(x, days, n_boot=500)
    lo_i, hi_i = S.cluster_ci(x, np.arange(1000), n_boot=500)  # coi như độc lập
    assert lo_c < x.mean() < hi_c
    assert (hi_c - lo_c) > 3 * (hi_i - lo_i)
    assert np.isnan(S.cluster_ci(np.array([0.1, 0.2]), np.array([0, 0]))).all()  # một cụm → không ước lượng được


def test_bucket_of_matches_table_bins():
    dims = {(d.kind, d.name): d for d in S.DIMS}
    assert S.bucket_of({"kind": "earnings", "sue": 2.5}, dims[("earnings", "sue")]) == "> 2"
    assert S.bucket_of({"kind": "earnings", "sue": None}, dims[("earnings", "sue")]) is None
    assert S.bucket_of({"kind": "rights", "sue": 2.5}, dims[("earnings", "sue")]) is None
    assert S.bucket_of({"kind": "cash_dividend", "yield": 0.05}, dims[("cash_dividend", "yield")]) == "4–7%"
    sell = dims[("insider_trade", "sell_pct")]
    assert S.bucket_of({"kind": "insider_trade", "direction": "sell", "pct_shares": 0.003}, sell) == "0,1–1%"
    assert S.bucket_of({"kind": "insider_trade", "direction": "buy", "pct_shares": 0.003}, sell) is None
    ds = dims[("insider_trade", "dir_stage")]
    assert S.bucket_of({"kind": "insider_trade", "direction": "buy", "stage": None}, ds) == "buy/?"


def test_liquidity_group():
    g = S.liquidity_group(pd.Series([5e8, 1e9, 4.9e9, 5e9, np.nan]))
    assert g.tolist()[1:4] == ["1–5 tỷ", "1–5 tỷ", "≥ 5 tỷ"] and pd.isna(g.iloc[0]) and pd.isna(g.iloc[4])
