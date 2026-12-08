"""Chia tỉ trọng theo rủi ro (ml/allocation.py)."""

import numpy as np
import pandas as pd
import pytest

from ml import allocation as AL


def _cov(vols, corr=0.0):
    v = np.array(vols)
    c = np.full((len(v), len(v)), corr)
    np.fill_diagonal(c, 1.0)
    names = [f"M{i}" for i in range(len(v))]
    return pd.DataFrame(c * np.outer(v, v), index=names, columns=names)


def test_inverse_vol_example_from_docs():
    w = AL.raw_weights("inverse_vol", _cov([0.015, 0.025, 0.04]))
    assert w.round(3).tolist() == [0.506, 0.304, 0.19]


def test_risk_parity_equal_contributions_and_correlation():
    cov = _cov([0.015, 0.025, 0.04])
    assert AL.raw_weights("risk_parity", cov).to_numpy() == pytest.approx(
        AL.raw_weights("inverse_vol", cov).to_numpy(), abs=1e-8
    )  # không tương quan → trùng nghịch đảo dao động
    c = _cov([0.02, 0.02, 0.02]).to_numpy()
    c[0, 1] = c[1, 0] = 0.9 * 0.02**2  # M0, M1 đi cùng nhau
    cov2 = pd.DataFrame(c, index=["M0", "M1", "M2"], columns=["M0", "M1", "M2"])
    w = AL.raw_weights("risk_parity", cov2)
    rc = AL.risk_contributions(w.to_numpy(), c)
    assert rc == pytest.approx([1 / 3] * 3, abs=1e-8)
    assert w["M2"] > 0.4 and w["M0"] == pytest.approx(w["M1"])  # mã "khác nhóm" nhận nhiều hơn


def test_caps():
    w = pd.Series({"A": 0.6, "B": 0.2, "C": 0.1, "D": 0.05, "E": 0.05})
    c = AL.apply_caps(w)  # 5 mã → trần 30%
    assert c.sum() == pytest.approx(1) and c["A"] == pytest.approx(0.30)
    assert c["B"] == pytest.approx(0.30)  # B cũng chạm trần sau khi nhận phần dư của A
    assert c["C"] / c["D"] == pytest.approx(2) and c["D"] == pytest.approx(c["E"])  # giữ tỉ lệ các mã còn lại
    three = AL.apply_caps(pd.Series({"A": 0.8, "B": 0.1, "C": 0.1}))
    assert three.to_numpy() == pytest.approx([0.5, 0.25, 0.25])  # 3 mã → trần 50%
    assert [AL.effective_ticker_cap(n) for n in (2, 4, 6, 10)] == pytest.approx([0.75, 0.375, 0.25, 0.25])
    sectors = {"A": "NH", "B": "NH", "C": "NH", "D": "BĐS", "E": "Thép", "F": "Thép"}
    s = AL.apply_caps(pd.Series(1 / 6, index=list("ABCDEF")), sectors)
    by = s.groupby(pd.Series(sectors)).sum()
    assert by["NH"] == pytest.approx(0.40) and by.max() <= 0.40 + 1e-9 and s.max() <= 0.25 + 1e-9  # 6 mã → 25%
    sec2 = {"A": "X", "B": "X", "C": "X", "D": "Y", "E": "Y"}
    two = AL.apply_caps(pd.Series(0.2, index=list("ABCDE")), sec2)
    # chỉ 2 ngành: trần 40% mỗi ngành chỉ chứa được 80% → nới tới 50%
    assert two.groupby(pd.Series(sec2)).sum().to_numpy() == pytest.approx([0.5, 0.5])
    assert two["D"] == pytest.approx(0.25) and two["A"] == pytest.approx(0.5 / 3)
    sec3 = {"A": "X", "B": "X", "C": "X", "D": "Y"}
    tight = AL.apply_caps(pd.Series(0.25, index=list("ABCD")), sec3)  # 4 mã → trần 37,5%; Y chỉ chứa 37,5%
    assert tight.groupby(pd.Series(sec3)).sum().to_numpy() == pytest.approx([0.625, 0.375])


def test_weights_from_returns():
    rng = np.random.default_rng(0)
    r = pd.DataFrame(rng.normal(0, [0.01, 0.02, 0.03, 0.04], size=(300, 4)), columns=list("ABCD"))
    r.loc[:250, "D"] = np.nan  # D mới niêm yết: thiếu lịch sử → bỏ
    for m in AL.METHODS:
        w = AL.weights(m, r)
        assert list(w.index) == ["A", "B", "C"] and w.sum() == pytest.approx(1)
    iv = AL.weights("inverse_vol", r)
    assert iv["A"] > iv["B"] > iv["C"]  # 3 mã: không áp trần mã
    assert AL.weights("equal", r.iloc[:, :0]).empty


def test_run_year_costs_and_no_lookahead():
    dates = pd.bdate_range("2024-01-01", periods=300)
    rng = np.random.default_rng(3)
    rets = pd.DataFrame(rng.normal(0, [0.01, 0.03], size=(300, 2)), index=dates, columns=["A", "B"])
    out = AL.run_year(rets, ["A", "B"], 260, 300, "equal", rebalance=21, cost=0.003)
    first = 0.5 * rets.iloc[260, 0] + 0.5 * rets.iloc[260, 1]
    assert out[0] == pytest.approx(first - 0.003)  # mua lần đầu: phí trên 100%
    # tỉ trọng ở phiên 260 chỉ dùng dữ liệu trước phiên 260: sửa lợi suất tương lai không đổi kết quả phiên 260
    fut = rets.copy()
    fut.iloc[261:] = 0.5
    assert AL.run_year(fut, ["A", "B"], 260, 300, "inverse_vol")[0] == pytest.approx(
        AL.run_year(rets, ["A", "B"], 260, 300, "inverse_vol")[0]
    )
    iv = AL.run_year(rets, ["A", "B"], 260, 300, "inverse_vol", cost=0.0)
    assert np.std(iv) < np.std(AL.run_year(rets, ["A", "B"], 260, 300, "equal", cost=0.0))
    st = AL._stats(np.array([0.1, -0.5, 0.2] + [0.0] * 30))
    assert st["max_drawdown"] == pytest.approx(-0.5) and st["return"] == pytest.approx(1.1 * 0.5 * 1.2 - 1)
