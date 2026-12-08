import numpy as np
import pandas as pd
import pytest
from sklearn import metrics as skm

from ml.common import metrics as m


def test_probability_metrics_match_sklearn():
    rng = np.random.default_rng(0)
    y = rng.integers(0, 2, 500)
    p = np.clip(0.5 + 0.3 * (y - 0.5) + rng.normal(0, 0.2, 500), 0.01, 0.99)
    assert m.log_loss(y, p) == pytest.approx(skm.log_loss(y, p))
    assert m.brier(y, p) == pytest.approx(skm.brier_score_loss(y, p))
    assert m.auc(y, p) == pytest.approx(skm.roc_auc_score(y, p))
    assert np.isnan(m.auc(np.ones(5), np.linspace(0, 1, 5)))

    y3 = rng.integers(0, 3, 300)
    p3 = rng.dirichlet([1, 1, 1], 300)
    assert m.log_loss(y3, p3) == pytest.approx(skm.log_loss(y3, p3, labels=[0, 1, 2]))
    assert m.brier(y3, p3) == pytest.approx(np.mean(((p3 - np.eye(3)[y3]) ** 2).sum(axis=1)))


def test_confident_accuracy_and_calibration():
    y = np.array([1, 1, 0, 0, 1])
    p = np.array([0.9, 0.7, 0.55, 0.2, 0.45])
    acc, cover = m.confident_accuracy(y, p, 0.6)  # mẫu 0, 1, 3 đủ tự tin; đều đúng
    assert (acc, cover) == (1.0, 0.6)
    assert m.confident_accuracy(y, np.full(5, 0.5), 0.6) == (pytest.approx(np.nan, nan_ok=True), 0.0)
    t = m.calibration_table(y, p, bins=5)
    assert t["n"].sum() == 5
    assert t.loc["0.8–1.0", "actual"] == 1.0


def test_ic_and_quantile_spread():
    dates = pd.bdate_range("2024-01-01", periods=10)
    rows = []
    for d in dates:
        for k in range(20):
            rows.append((d, k, k * 0.01))  # điểm xếp đúng thứ tự lợi suất
    df = pd.DataFrame(rows, columns=["date", "score", "ret"])
    ic = m.ic_series(df, "score", "ret")
    assert len(ic) == 10 and np.allclose(ic, 1.0)
    df["ret_rev"] = -df["ret"]
    assert np.allclose(m.ic_series(df, "score", "ret_rev"), -1.0)
    s = m.ic_summary(ic)
    assert s["n"] == 10 and s["positive"] == 1.0
    q = m.quantile_returns(df, "score", "ret", n=5)
    assert list(q.columns) == [1, 2, 3, 4, 5]
    assert (q[5] > q[1]).all()
    # nhóm 5 = mã 16–19, nhóm 1 = mã 0–3
    assert m.spread_series(df, "score", "ret", n=5).iloc[0] == pytest.approx(0.175 - 0.015)
    assert m.ic_series(df[df["score"] < 9], "score", "ret").empty  # < 10 mã/ngày thì bỏ


def test_interval_coverage_and_period_helpers():
    assert m.interval_coverage([1, 2, 3, 4], [0, 0, 0, 5], [2, 2, 2, 6]) == 0.5
    df = pd.DataFrame({"date": pd.to_datetime(["2024-01-02", "2024-01-03", "2024-02-01"]), "x": [1.0, 3.0, 5.0]})
    per = m.per_period(df, lambda g: g["x"].mean())
    assert per.to_dict() == {pd.Period("2024-01", "M"): 2.0, pd.Period("2024-02", "M"): 5.0}
    a = pd.Series([0.55, 0.52, 0.50, 0.58])
    b = pd.Series([0.50, 0.53, 0.49, 0.50])
    assert m.beats_share(a, b) == 0.75
    assert m.beats_share(b, a, higher_is_better=False) == 0.75


def test_too_good():
    assert m.too_good("auc", 0.55) is None
    assert m.too_good("auc", 0.70)
    assert m.too_good("auc", 0.30)  # đảo dấu vẫn là tín hiệu quá mạnh
    assert m.too_good("ic", 0.05) is None
    assert m.too_good("ic", -0.3)
    assert m.too_good("sharpe", 9.0) is None
