import numpy as np
import pandas as pd
import pytest

from core import paths
from core.storage import LocalStorage
from features import market as M
from ml import regime as R


@pytest.mark.parametrize(
    ("close", "ma50", "ma200", "breadth", "vol", "label"),
    [
        (110, 105, 100, 60, 0.5, R.UP),
        (110, 105, 100, 40, 0.5, R.SIDEWAYS),  # giá tăng nhưng phần lớn mã yếu
        (90, 95, 100, 30, 0.5, R.DOWN),
        (90, 95, 100, 30, 0.95, R.VOLATILE),  # dao động cao được ưu tiên
        (100, 101, 99, 50, None, R.SIDEWAYS),
        (110, 105, 100, None, None, R.UP),  # chưa có độ rộng: chỉ xét giá
        (110, float("nan"), 100, 60, 0.2, R.SIDEWAYS),
    ],
)
def test_regime_rules(close, ma50, ma200, breadth, vol, label):
    r = R.classify(close, ma50, ma200, breadth, vol)
    assert r.label == label and r.reason


def test_vol_rank_uses_only_past():
    v = pd.Series(list(np.linspace(1, 2, 300)) + [5.0, 0.5])
    rk = R.vol_rank(v)
    assert rk.iloc[:250].isna().all()
    assert rk.iloc[-2] == 1.0 and rk.iloc[-1] == 0.0


def _series(start, n, f):
    d = pd.bdate_range("2024-01-01", periods=n)
    c = np.array([f(i) for i in range(n)], dtype=float)
    return pd.DataFrame({"date": d, "open": c, "high": c, "low": c, "close": c, "volume": 1e5, "value": 2e9})


def test_build_market_tables(tmp_path, monkeypatch):
    st = LocalStorage(tmp_path)
    n = 320
    st.write_parquet(paths.index_processed("VNINDEX"), _series("x", n, lambda i: 1000 + i))
    names = []
    for k in range(60):  # 40 mã tăng, 20 mã giảm
        t = f"A{k:02d}"
        names.append(t)
        up = k < 40
        st.write_parquet(
            paths.price_processed(t), _series("x", n, lambda i, up=up, k=k: 50 + (i if up else -i / 10) + k)
        )
    st.write_parquet(paths.price_processed("OLD"), _series("x", 100, lambda i: 10.0))  # ngừng giao dịch từ lâu
    names.append("OLD")
    monkeypatch.setattr(M.tickers, "sector_of", lambda t: "Ngân hàng" if t < "A30" else "Bán lẻ")
    out = M.build(st, names)
    m = out["market"]
    assert m["breadth"].iloc[-1] == pytest.approx(40 / 60 * 100, abs=0.1)
    assert m["regime"].iloc[-1] == R.UP
    snap = out["tickers"].set_index("ticker")
    assert not snap.loc["OLD", "active"] and pd.isna(snap.loc["OLD", "rank_3m"])
    assert snap.loc["A39", "rank_3m"] > snap.loc["A45", "rank_3m"]
    assert snap["rank_3m"].max() == 100.0
    sec = out["sectors"]
    assert set(sec["sector"]) == {"Ngân hàng", "Bán lẻ"} and sec["rank"].tolist() == [1, 2]
    assert st.exists(paths.FEATURES_MARKET) and st.exists(paths.FEATURES_TICKERS) and st.exists(paths.FEATURES_SECTORS)


def test_breadth_carries_forward_for_non_trading_tickers(tmp_path, monkeypatch):
    st = LocalStorage(tmp_path)
    n = 260
    st.write_parquet(paths.index_processed("VNINDEX"), _series("x", n, lambda i: 1000 + i))
    names = []
    for k in range(60):
        t = f"B{k:02d}"
        names.append(t)
        df = _series("x", n, lambda i: 50 + i)
        if k < 30:
            df = df.iloc[:-2]  # nửa số mã chưa có 2 phiên cuối (chưa cập nhật / không giao dịch)
        st.write_parquet(paths.price_processed(t), df)
    monkeypatch.setattr(M.tickers, "sector_of", lambda t: None)
    m = M.build(st, names)["market"]
    assert m["breadth"].iloc[-1] == pytest.approx(100.0)  # không bị lệch chỉ còn 30 mã


def test_fundamental_inputs_and_sector_valuation(tmp_path, monkeypatch):
    from features import fundamental as FU
    from pipelines import financials as F

    st = LocalStorage(tmp_path)
    q = pd.DataFrame({"year": [2025, 2026, 2026, 2026], "quarter": [4, 1, 2, 3], F.PARENT_PROFIT: [1e9, 2e9, 3e9, 4e9]})
    st.write_parquet(paths.financials_processed("income_statement", "quarter", "AAA"), q)
    st.write_parquet(
        paths.financials_processed("balance_sheet", "quarter", "AAA"),
        q.assign(**{F.EQUITY: 50e9}).drop(columns=[F.PARENT_PROFIT]),
    )
    st.write_parquet(paths.financials_processed("ratio", "quarter", "AAA"), q.assign(numberOfSharesMktCap=1e6))
    gap = q.drop(index=1)  # thiếu Q1 → không tính được lợi nhuận 4 quý
    st.write_parquet(paths.financials_processed("income_statement", "quarter", "GAP"), gap)
    df = FU.build(st, ["AAA", "GAP", "NOP"])
    a = df.set_index("ticker").loc["AAA"]
    assert a["earnings"] == 10e9 and a["eps"] == 10_000 and a["bvps"] == 50_000 and a["period"] == "Q3/2026"
    assert set(df["ticker"]) == {"AAA", "GAP"} and pd.isna(df.set_index("ticker").loc["GAP", "eps"])
    assert FU.valuation(100_000, 10_000, 50_000) == (10.0, 2.0)
    assert FU.valuation(100_000, -5, 0) == (None, None)

    snap = pd.DataFrame(
        {
            "ticker": ["A1", "A2", "A3", "A4", "B1"],
            "close": [10.0, 20, 30, 40, 10],
            "active": True,
            "sector": ["X", "X", "X", "X", "Y"],
            "ret_3m": 1.0,
            "above_ma50": True,
        }
    )
    fund = pd.DataFrame({"ticker": ["A1", "A2", "A3", "A4", "B1"], "eps": [1.0, 1, 1, -1, 1], "bvps": 10.0})
    sec = M.sector_table(M.add_valuation(snap, fund)).set_index("sector")
    assert sec.loc["X", "pe_median"] == 20.0 and sec.loc["X", "pb_median"] == 2.5  # A4 lỗ: không tính P/E
    assert pd.isna(sec.loc["Y", "pe_median"])  # < 3 mã
