import numpy as np
import pandas as pd
import pytest

from features import technical as ta


def _s(values):
    return pd.Series(values, dtype="float64")


def test_sma_needs_full_window():
    s = ta.sma(_s([1, 2, 3, 4]), 3)
    assert s.isna().tolist() == [True, True, False, False]
    assert s.iloc[-1] == pytest.approx(3.0)


def test_rsi_extremes_and_flat():
    assert ta.rsi(_s(range(1, 40))).iloc[-1] == 100.0
    assert ta.rsi(_s(range(40, 1, -1))).iloc[-1] == pytest.approx(0.0)
    assert ta.rsi(_s([10] * 30)).iloc[-1] == 50.0
    assert ta.rsi(_s(range(10))).isna().all()  # chưa đủ 14 phiên


def test_rsi_wilder_example():
    # Chuỗi xen kẽ +2 / −1, phiên cuối là phiên giảm. Ở trạng thái ổn định của làm trơn Wilder
    # (a = 1/14), ngay sau phiên giảm: RS = 2·(1 − a) = 26/14 → RSI = 100 − 100/(1 + RS) = 65.
    vals = [100.0]
    for i in range(200):
        vals.append(vals[-1] + (2 if i % 2 == 0 else -1))
    assert ta.rsi(_s(vals)).iloc[-1] == pytest.approx(65.0, abs=0.01)


def test_macd_zero_on_flat_series():
    m = ta.macd(_s([50] * 60))
    assert m.iloc[-1].abs().max() == pytest.approx(0.0)


def test_bollinger_contains_mid_and_pct_b():
    rng = np.random.default_rng(0)
    c = _s(100 + rng.normal(0, 1, 100).cumsum())
    bb = ta.bollinger(c)
    last = bb.iloc[-1]
    assert last.lower < last.mid < last.upper
    sd = c.tail(20).std(ddof=0)
    assert last.upper - last.mid == pytest.approx(2 * sd)
    assert last.pct_b == pytest.approx((c.iloc[-1] - last.lower) / (last.upper - last.lower))


def test_atr_constant_range():
    n = 40
    df = pd.DataFrame({"high": [102.0] * n, "low": [100.0] * n, "close": [101.0] * n})
    assert ta.atr(df).iloc[-1] == pytest.approx(2.0)


def test_atr_counts_gaps():
    # Phiên sau mở cửa nhảy lên: true range = high − close hôm trước
    df = pd.DataFrame({"high": [11.0, 21.0], "low": [9.0, 20.0], "close": [10.0, 20.5]})
    assert ta.atr(df, n=1).iloc[-1] == pytest.approx(11.0)


def test_pct_change():
    c = _s([100, 110, 121])
    assert ta.pct_change(c, 1) == pytest.approx(10.0)
    assert ta.pct_change(c, 2) == pytest.approx(21.0)
    assert ta.pct_change(c, 5) is None


def test_last_cross():
    a = _s([1, 1, 1, 3, 3])
    b = _s([2, 2, 2, 2, 2])
    assert ta.last_cross(a, b, 5) == 1
    assert ta.last_cross(b, a, 5) == -1
    assert ta.last_cross(a, b, 1) == 0  # lần cắt nằm ngoài 1 phiên gần nhất
    assert ta.last_cross(_s([1, 3, 1]), _s([2, 2, 2]), 5) == -1  # lấy lần gần nhất
