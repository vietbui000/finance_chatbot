import numpy as np
import pandas as pd
import pytest

from core import paths
from core.storage import get_storage
from ml.common import dataset as ds
from ml.common.backtest import simulate

CAL = pd.bdate_range("2024-01-01", periods=40)


def _write(t: str, dates, close, value=6e9, unadj: dict | None = None):
    st = get_storage()
    n = len(dates)
    c = np.asarray(close, dtype=float)
    df = pd.DataFrame({"date": dates, "open": c, "high": c, "low": c, "close": c, "volume": 1000.0, "value": value})
    st.write_parquet(paths.price_processed(t), df)
    if unadj is not None:
        u = pd.DataFrame(
            {
                "date": dates,
                "exchange": "HOSE",
                "at_ceiling": pd.array(unadj.get("ceiling", [False] * n), dtype="boolean"),
                "at_floor": pd.array(unadj.get("floor", [False] * n), dtype="boolean"),
            }
        )
        st.write_parquet(paths.price_unadjusted(t), u)


@pytest.fixture
def panel():
    st = get_storage()
    st.write_parquet(paths.index_processed("VNINDEX"), pd.DataFrame({"date": CAL, "close": 1000.0}))
    ceiling = [False] * 40
    ceiling[3] = True
    _write("AAA", CAL, 10 * 1.01 ** np.arange(40), unadj={"ceiling": ceiling})
    gap = CAL.delete([10, 11])  # BBB không giao dịch phiên 10, 11
    _write("BBB", gap, np.arange(38) + 100.0, value=1e9)
    _write("CCC", CAL[:15], [5.0] * 15)  # huỷ niêm yết sau 15 phiên, không có giá gốc
    return ds.build_panel()


def test_build_and_load(panel):
    assert set(panel["ticker"].astype(str)) == {"AAA", "BBB", "CCC"}
    assert len(panel) == 40 + 38 + 15
    assert panel.loc[panel["ticker"] == "AAA", "at_ceiling"].sum() == 1
    assert panel.loc[panel["ticker"] == "CCC", "at_ceiling"].isna().all()
    df = ds.load_prices(start=CAL[5], tickers=["AAA", "CCC"], columns=["close"])
    assert list(df.columns) == ["date", "ticker", "close"]
    assert set(df["ticker"].astype(str)) == {"AAA", "CCC"}
    assert df["date"].min() == CAL[5]
    assert len(df) == 35 + 10


def test_load_without_panel_raises():
    with pytest.raises(FileNotFoundError):
        ds.load_prices()


def test_forward_and_past_returns_follow_market_calendar(panel):
    cal = ds.calendar(panel)
    assert len(cal) == 40
    f = ds.forward_returns(panel, 5, cal)
    aaa = panel["ticker"] == "AAA"
    assert np.allclose(f[aaa].iloc[:35], 1.01**5 - 1)
    assert f[aaa].iloc[35:].isna().all()  # chưa đủ phiên
    bbb = panel[panel["ticker"] == "BBB"].reset_index(drop=True)
    fb = ds.forward_returns(bbb, 2, cal)
    # phiên 9 → đích phiên 11 (BBB nghỉ) → dùng giá gần nhất trước đó (phiên 9): lợi suất 0
    assert fb.iloc[9] == pytest.approx(0.0)
    assert fb.iloc[8] == pytest.approx(1 / 108)  # phiên 8 (108) → phiên 10 nghỉ → giá phiên 9 (109)
    ccc = panel["ticker"] == "CCC"
    assert np.allclose(f[ccc], 0.0)  # huỷ niêm yết giữa kỳ → bán ở giá cuối, không bỏ mẫu
    p = ds.past_returns(panel, 5, skip=1, cal=cal)
    assert np.allclose(p[aaa].iloc[5:], 1.01**4 - 1)
    assert p[aaa].iloc[:5].isna().all()


def test_liquid_counts_missing_sessions_as_zero(panel):
    liq = ds.liquid(panel, min_value=5e9, window=20)
    aaa = panel["ticker"] == "AAA"
    assert not liq[aaa].iloc[:19].any() and liq[aaa].iloc[19:].all()
    assert not liq[panel["ticker"] == "BBB"].any()


def test_tradable_feeds_backtest(panel):
    px = pd.concat([panel, ds.tradable(panel)], axis=1).rename(columns={"close": "adj_close"})
    assert not px.loc[(px["ticker"] == "AAA") & (px["date"] == CAL[3]), "can_buy"].iloc[0]
    assert px.loc[px["ticker"] == "CCC", "can_buy"].all()  # không có dữ liệu trần/sàn → giao dịch được
    sc = px[px["ticker"] == "AAA"][["date", "ticker"]].assign(score=1.0)
    bt = simulate(sc, px, top_n=1, rebalance_every=1)
    first_buy = bt.trades.loc[bt.trades["side"] == "buy", "date"].min()
    assert first_buy == CAL[1]
    sc2 = sc[sc["date"] >= CAL[2]]  # điểm ngày 2 → khớp phiên 3, đang ở giá trần → chờ phiên 4
    bt2 = simulate(sc2, px, top_n=1, rebalance_every=1)
    assert bt2.trades.loc[bt2.trades["side"] == "buy", "date"].min() == CAL[4]


def test_remote_backend_keeps_versioned_local_copy(panel, tmp_path):
    from core.storage import CachedStorage, LocalStorage

    class Remote(CachedStorage):  # không phải LocalStorage → đi đường bản sao trên máy
        downloads = 0

        def read_bytes(self, key):
            if key == paths.PANEL_PRICES:
                Remote.downloads += 1
            return self.inner.read_bytes(key)

    remote = Remote(LocalStorage(get_storage().root), ttl=0)
    a = ds.load_prices(storage=remote, tickers=["AAA"])
    b = ds.load_prices(storage=remote, start=CAL[30])
    assert Remote.downloads == 1  # lần hai đọc bản sao
    assert len(a) == 40 and b["date"].min() == CAL[30]
    ds.build_panel(storage=get_storage())  # dựng lại → phiên bản mới
    meta = get_storage().read_json(paths.PANEL_META)
    meta["version"] += "-new"
    get_storage().write_json(paths.PANEL_META, meta)
    ds.load_prices(storage=remote)
    assert Remote.downloads == 2
