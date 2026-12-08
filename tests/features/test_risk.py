import numpy as np
import pandas as pd
import pytest

from features import risk


def _prices(close, start="2022-01-03", value=10e9) -> pd.DataFrame:
    d = pd.bdate_range(start, periods=len(close))
    return pd.DataFrame({"date": d, "close": np.asarray(close, dtype=float), "value": value})


def test_daily_vol_and_drawdown():
    c = pd.Series([100, 110, 99, 108.9] * 10, dtype=float)
    assert risk.daily_vol(c, 20) == pytest.approx(c.pct_change().tail(20).std() * 100)
    assert risk.max_drawdown(pd.Series([100, 120, 60, 90] + [90] * 20, dtype=float)) == pytest.approx(-50.0)
    assert risk.max_drawdown(pd.Series([1.0, 2.0])) is None  # quá ít phiên
    assert risk.daily_vol(pd.Series([1.0, 2.0]), 20) is None


def test_worst_month_and_var_use_21_session_returns():
    # 300 phiên tăng đều, rồi một đoạn giảm 30% trong 21 phiên, rồi đi ngang
    up = np.linspace(100, 200, 300)
    crash = np.linspace(200, 140, 22)[1:]
    c = pd.Series(np.concatenate([up, crash, [140.0] * 30]))
    assert risk.worst_month(c) == pytest.approx(-30.0, abs=0.5)
    assert risk.var_month(c.head(200)) is None  # chưa đủ 1 năm lợi suất 21 phiên
    v = risk.var_month(c)
    assert v is not None and v < 0
    assert risk.var_month(pd.Series(np.linspace(100, 300, 600))) > 0  # chỉ tăng: "tháng xấu" vẫn có lãi


def test_beta():
    rng = np.random.default_rng(1)
    idx_ret = rng.normal(0, 0.01, 300)
    d = pd.bdate_range("2024-01-01", periods=301)
    idx = pd.Series(100 * np.cumprod(np.r_[1, 1 + idx_ret]), index=d)
    stock = pd.Series(100 * np.cumprod(np.r_[1, 1 + 1.5 * idx_ret]), index=d)
    assert risk.beta(stock, idx) == pytest.approx(1.5, rel=1e-6)
    assert risk.beta(stock.head(30), idx.head(30)) is None


def test_days_to_sell():
    assert risk.days_to_sell(1e9, 5e9) == pytest.approx(2.0)  # 10% của 5 tỷ = 0,5 tỷ/phiên
    assert risk.days_to_sell(1e9, None) is None


def test_profile_and_money():
    rng = np.random.default_rng(2)
    c = 100 * np.cumprod(1 + rng.normal(0, 0.02, 800))
    df = _prices(c)
    p = risk.profile(df, df.assign(close=df["close"] * 2))  # chỉ số = 2 × giá → beta 1
    assert p.sessions == 800 and p.beta == pytest.approx(1.0)
    assert 1.5 < p.vol20 < 2.8 and p.max_drawdown_1y < 0 and p.var95_month < 0
    assert p.avg_value_20 == pytest.approx(10e9)
    assert p.loss_in_bad_month(10e6) == pytest.approx(10e6 * (1 + p.var95_month / 100))
    short = risk.profile(_prices([10.0, 11.0]))
    assert short.var95_month is None and short.loss_in_bad_month() is None


def test_var_backtest_has_no_lookahead_and_is_calibrated_on_iid_returns():
    rng = np.random.default_rng(3)
    c = pd.Series(100 * np.cumprod(1 + rng.normal(0.0003, 0.02, 4000)))
    bt = risk.var_backtest(c)
    assert len(bt) > 100 and set(bt.columns) == {"date", "var", "next_return", "exceeded"}
    rate, n = risk.exceedance_rate([bt])
    assert n == len(bt) and 0.02 < rate < 0.09  # quanh 5% với lợi suất độc lập cùng phân phối
    # Mốc đầu tiên: VaR chỉ dùng dữ liệu tới chính mốc đó
    t0 = bt["date"].iloc[0]
    past = risk.period_returns(c).iloc[: t0 + 1].dropna()
    assert bt["var"].iloc[0] == pytest.approx(past.tail(risk.VAR_WINDOW).quantile(0.05))
