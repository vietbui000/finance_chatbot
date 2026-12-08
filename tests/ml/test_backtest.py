import numpy as np
import pandas as pd
import pytest

from ml.common.backtest import NO_COSTS, Costs, simulate

DATES = pd.bdate_range("2024-01-01", periods=30)


def _prices(series: dict[str, list[float]], dates=DATES, **extra) -> pd.DataFrame:
    rows = []
    for t, c in series.items():
        df = pd.DataFrame({"date": dates[: len(c)], "ticker": t, "adj_close": c, "value": 10e9})
        for k, v in extra.get(t, {}).items():
            df[k] = v
        rows.append(df)
    return pd.concat(rows, ignore_index=True)


def _scores(per_day: dict[str, list[float]], dates=DATES) -> pd.DataFrame:
    return pd.concat(
        [pd.DataFrame({"date": dates[: len(v)], "ticker": t, "score": v}) for t, v in per_day.items()],
        ignore_index=True,
    )


def test_buy_and_hold_one_stock_pays_one_buy_cost():
    g = 1.01
    px = _prices({"AAA": list(100 * g ** np.arange(30))})
    sc = _scores({"AAA": [1.0] * 30})
    bt = simulate(sc, px, top_n=1, rebalance_every=5)
    # điểm ngày 0 → mua ở giá đóng cửa ngày 1 → hưởng lãi từ ngày 2 đến 29 (28 phiên)
    assert bt.daily["equity"].iloc[-1] == pytest.approx(g**28 * (1 - Costs().buy))
    assert bt.trades["side"].tolist() == ["buy"]
    assert bt.daily["positions"].iloc[-1] == 1
    s = bt.summary()
    assert s["total_return"] == pytest.approx(g**28 * (1 - Costs().buy) - 1)
    assert s["max_drawdown"] == pytest.approx(-Costs().buy)


def test_perfect_foresight_score_earns_nothing_with_lag():
    # Mỗi ngày một mã tăng 10%, mã kia đứng; điểm ngày s = lợi suất ngày s+1 (nhìn trước 1 phiên).
    # Khớp lệnh ở phiên s+1 (sau cú tăng) → không ăn được gì.
    a, b = [100.0], [100.0]
    for t in range(1, 30):
        a.append(a[-1] * (1.1 if t % 2 == 0 else 1.0))
        b.append(b[-1] * (1.1 if t % 2 == 1 else 1.0))
    px = _prices({"AAA": a, "BBB": b})
    ret = px.pivot(index="date", columns="ticker", values="adj_close").pct_change().shift(-1)
    sc = ret.stack().rename("score").reset_index()
    bt = simulate(sc, px, top_n=1, rebalance_every=1, costs=NO_COSTS, settlement=0)
    assert bt.daily["gross"].abs().max() == pytest.approx(0.0)
    with pytest.raises(ValueError):
        simulate(sc, px, top_n=1, lag=0)


def test_t_plus_2_blocks_early_sell():
    px = _prices({"AAA": [10.0] * 30, "BBB": [10.0] * 30})
    sc = _scores({"AAA": [1.0, 0.0] * 15, "BBB": [0.0, 1.0] * 15})  # đổi mã mỗi ngày
    bt = simulate(sc, px, top_n=1, rebalance_every=1)
    tr = bt.trades
    for t in ("AAA", "BBB"):
        buys = tr[(tr["ticker"] == t) & (tr["side"] == "buy")]["date"]
        sells = tr[(tr["ticker"] == t) & (tr["side"] == "sell")]["date"]
        for s in sells:
            last_buy = buys[buys < s].max()
            assert len(pd.bdate_range(last_buy, s)) - 1 >= 2
    assert (bt.daily["cash"] > -1e-9).all()
    assert bt.daily["positions"].max() <= 2


def test_switch_pays_round_trip_costs():
    px = _prices({"AAA": [10.0] * 30, "BBB": [10.0] * 30})
    sc = _scores({"AAA": [1.0] * 5 + [0.0] * 25, "BBB": [0.0] * 5 + [1.0] * 25})
    c = Costs()
    bt = simulate(sc, px, top_n=1, rebalance_every=5, costs=c)
    # mua AAA (phiên 1) → bán AAA + mua BBB (phiên 6, điểm ngày 5)
    assert bt.daily["equity"].iloc[-1] == pytest.approx((1 - c.buy) * (1 - c.sell - c.buy))
    assert bt.daily["cost"].sum() == pytest.approx(c.buy + c.sell + c.buy)


def test_cannot_buy_at_ceiling_and_liquidity_filter():
    px = _prices(
        {"AAA": [10.0] * 30, "BBB": [10.0] * 30, "CCC": [10.0] * 30},
        AAA={"can_buy": False},  # trắng bên bán cả kỳ
    )
    px.loc[px["ticker"] == "CCC", "value"] = 1e8  # 0,1 tỷ/phiên
    sc = _scores({"AAA": [3.0] * 30, "BBB": [1.0] * 30, "CCC": [2.0] * 30})
    bt = simulate(sc, px, top_n=2, rebalance_every=5, min_value=5e9)
    bought = set(bt.trades["ticker"])
    assert bought == {"BBB"}
    assert bt.daily["cash"].iloc[-1] == pytest.approx(0.5, abs=0.01)  # một suất để tiền mặt


def test_stale_position_is_exited():
    px = _prices({"AAA": [10.0] * 8, "BBB": [10.0] * 30})  # AAA ngừng giao dịch sau 8 phiên
    sc = _scores({"AAA": [1.0] * 8, "BBB": [0.0] * 8})
    bt = simulate(sc, px, top_n=1, rebalance_every=100, stale_exit=5)
    sells = bt.trades[bt.trades["side"] == "sell"]
    assert sells["ticker"].tolist() == ["AAA"]
    assert sells["date"].iloc[0] == DATES[7 + 5]
    assert bt.daily["positions"].iloc[-1] == 0


def test_by_year():
    dates = pd.bdate_range("2023-06-01", "2024-06-28")
    px = _prices({"AAA": list(np.linspace(10, 20, len(dates)))}, dates=dates)
    sc = _scores({"AAA": [1.0] * len(dates)}, dates=dates)
    y = simulate(sc, px, top_n=1).by_year()
    assert list(y.index) == [2023, 2024]
    assert (y["total_return"] > 0).all()
