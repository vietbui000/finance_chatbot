"""/danhmuc phanbo — chia tỉ trọng theo rủi ro."""

import numpy as np
import pandas as pd
import pytest

from bot import wording
from bot.handlers import danhmuc
from bot.services import allocation as AC
from core import paths
from core.storage import LocalStorage

VOLS = {"AAA": 0.01, "BBB": 0.02, "CCC": 0.03, "DDD": 0.04, "NEW": 0.02}


@pytest.fixture
def store(tmp_path, monkeypatch):
    st = LocalStorage(tmp_path)
    rng = np.random.default_rng(0)
    for t, v in VOLS.items():
        n = 400 if t != "NEW" else 60  # NEW: mới niêm yết
        c = 20_000 * np.cumprod(1 + rng.normal(0, v, n))
        d = pd.bdate_range(end="2026-12-08", periods=n)
        st.write_parquet(
            paths.price_processed(t),
            pd.DataFrame({"date": d, "open": c, "high": c, "low": c, "close": c, "volume": 1e6, "value": 1e10}),
        )
    sectors = {"AAA": "Ngân hàng", "BBB": "Ngân hàng", "CCC": "Bất động sản", "DDD": None, "NEW": "Bán lẻ"}
    monkeypatch.setattr(AC.tickers, "sector_of", lambda t: sectors.get(t))
    return st


@pytest.mark.parametrize(
    "s,want",
    [("200tr", 2e8), ("1,5ty", 1.5e9), ("2tỷ", 2e9), ("150.000.000", 1.5e8), ("FPT", None), ("1000", None)],
)
def test_parse_capital(s, want):
    assert danhmuc.parse_capital(s) == want


def test_build_plan(store):
    p = AC.build(["AAA", "BBB", "CCC", "DDD", "NEW", "XXX"], storage=store)
    assert p.short_history == ["NEW"] and p.missing == ["XXX"] and p.capital == AC.DEFAULT_CAPITAL
    assert [m.key for m in p.methods] == ["equal", "inverse_vol", "risk_parity"]
    iv = p.method("inverse_vol").weights
    assert p.ticker_cap == pytest.approx(0.375)  # 4 mã: trần nới thành 1,5/4
    assert sum(iv.values()) == pytest.approx(1) and iv["AAA"] > iv["BBB"] and iv["CCC"] > iv["DDD"]
    assert iv["AAA"] + iv["BBB"] == pytest.approx(0.40)  # cùng ngân hàng: trần ngành 40%
    assert max(iv.values()) <= 0.375 + 1e-9
    for m in p.methods:
        assert m.var95_month is not None and m.var95_month < 0
    # dồn vào mã ít dao động → dao động danh mục thấp hơn chia đều
    assert p.method("inverse_vol").vol_month < p.method("equal").vol_month
    rp = p.method("risk_parity").weights
    assert p.tickers == sorted(rp, key=lambda t: -rp[t])  # hiển thị theo tỉ trọng cân bằng rủi ro


def test_build_with_holdings_and_text(store):
    p = AC.build(["AAA", "CCC"], quantities={"AAA": 1000, "CCC": 3000}, storage=store)
    assert p.methods[0].key == "current" and p.ticker_cap == pytest.approx(0.75)
    assert p.capital == pytest.approx(1000 * _last(store, "AAA") + 3000 * _last(store, "CCC"))
    text = danhmuc.allocation_text(p)
    assert "<pre>" in text and "Hiện" in text and "tối đa 75% (ít mã nên nới từ 25%)" in text
    assert wording.check(text) == [] and len(text) < 4096
    assert AC.build(["AAA"], storage=store) is None  # 1 mã: không chia được


def _last(store, t):
    return float(store.read_parquet(paths.price_processed(t))["close"].iloc[-1])
