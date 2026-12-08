import numpy as np
import pandas as pd
import pytest

from bot import wording
from bot.handlers import danhmuc, xoadulieu
from bot.services import portfolio as PF
from bot.services import users as U
from core import paths
from core.db import make_engine
from core.schema import alerts_sent
from core.storage import LocalStorage

# ---------------------------------------------------------------- users / danh mục trong SQLite


@pytest.fixture
def engine(tmp_path):
    e = make_engine(f"sqlite:///{tmp_path / 'app.db'}")
    yield e
    e.dispose()


def test_settings_and_subscribers(engine):
    U.set_setting(1, U.MARKET_SUMMARY, True, engine)
    U.set_setting(2, U.MARKET_SUMMARY, True, engine)
    U.set_setting(3, "other", 1, engine)
    assert U.subscribers(engine=engine) == [1, 2]
    U.set_setting(2, U.MARKET_SUMMARY, None, engine)
    assert U.subscribers(engine=engine) == [1] and U.get_settings(2, engine) == {}
    assert U.get_settings(99, engine) == {}


def test_holdings_upsert_remove_and_limit(engine):
    U.set_holdings(7, {"FPT": 1000, "VCB": 500}, engine)
    U.set_holdings(7, {"FPT": 2000, "VCB": 0, "HPG": 100}, engine)  # ghi đè, 0 = bỏ
    assert U.holdings(7, engine) == [U.Holding("FPT", 2000), U.Holding("HPG", 100)]
    assert U.remove_holdings(7, ["HPG"], engine) == 1
    with pytest.raises(U.TooManyHoldings):
        U.set_holdings(7, {f"A{i:02d}": 1 for i in range(U.MAX_HOLDINGS)}, engine)
    assert [h.ticker for h in U.holdings(7, engine)] == ["FPT"]  # lỗi → không lưu gì
    assert U.remove_holdings(7, None, engine) == 1 and U.holdings(7, engine) == []


def test_delete_user_removes_everything(engine):
    U.set_holdings(5, {"FPT": 10}, engine)
    U.set_setting(5, U.MARKET_SUMMARY, True, engine)
    U.set_holdings(6, {"FPT": 10}, engine)
    with engine.begin() as c:
        c.execute(
            alerts_sent.insert().values(
                telegram_id=5, ticker="FPT", alert_type="x", dedup_key="k", sent_at=pd.Timestamp.now(tz="UTC")
            )
        )
    n = U.data_summary(5, engine)
    assert n == {"user": 1, "portfolio": 1, "watchlist": 0, "alerts": 1}
    assert "danh mục (1 mã)" in xoadulieu.describe(n)
    assert U.delete_user(5, engine) is True
    assert not any(U.data_summary(5, engine).values())
    assert U.holdings(6, engine) == [U.Holding("FPT", 10)]  # người khác không bị ảnh hưởng
    assert U.delete_user(5, engine) is False


# ---------------------------------------------------------------- nhập liệu /danhmuc


@pytest.mark.parametrize(("s", "q"), [("1000", 1000), ("1.000", 1000), ("1,500", 1500), ("12.345.000", 12345000)])
def test_parse_quantity(s, q):
    assert danhmuc.parse_quantity(s) == q


@pytest.mark.parametrize("s", ["1.5", "abc", "-100", "10.00"])
def test_parse_quantity_rejects(s):
    with pytest.raises(danhmuc.InputError):
        danhmuc.parse_quantity(s)


def test_parse_pairs():
    assert danhmuc.parse_pairs(["fpt", "1000", "VCB", "0"]) == {"FPT": 1000, "VCB": 0}
    with pytest.raises(danhmuc.InputError):
        danhmuc.parse_pairs(["FPT"])


# ---------------------------------------------------------------- phân tích


def _write(st, t, close, value=20e9):
    d = pd.bdate_range(end="2026-12-07", periods=len(close))
    c = np.asarray(close, dtype=float)
    st.write_parquet(
        paths.price_processed(t),
        pd.DataFrame({"date": d, "open": c, "high": c, "low": c, "close": c, "volume": value / c, "value": value}),
    )


def _walk(seed, n=900, vol=0.02):
    return 10_000 * np.cumprod(1 + np.random.default_rng(seed).normal(0, vol, n))


@pytest.fixture
def store(tmp_path, monkeypatch):
    st = LocalStorage(tmp_path)
    a, b = _walk(1), _walk(2)
    _write(st, "AAA", a)
    _write(st, "BBB", b)
    _write(st, "AAC", a * 1.5)  # cùng đường giá với AAA → tương quan 1
    _write(st, "NEW", _walk(3, n=100))
    _write(st, "ILL", _walk(4), value=50e6)  # GTGD 50 triệu/phiên
    sectors = {"AAA": "Ngân hàng", "AAC": "Ngân hàng", "BBB": "Bán lẻ", "NEW": "Bán lẻ", "ILL": "Bán lẻ"}
    monkeypatch.setattr(PF.tickers, "sector_of", lambda t: sectors.get(t))
    return st


def test_diversified_portfolio(store):
    r = PF.analyse([U.Holding("AAA", 1000), U.Holding("BBB", 1000)], store)
    assert r.total == pytest.approx(sum(p.value for p in r.positions))
    assert sum(p.weight for p in r.positions) == pytest.approx(100)
    assert r.var95_month < 0 and r.var_undiversified < 0
    assert r.var95_month > r.var_undiversified  # hai mã độc lập bù trừ nhau → lỗ tháng xấu nhẹ hơn
    assert abs(r.avg_corr) < 0.2 and r.pairs == []
    assert r.left_after_bad_month() == pytest.approx(r.total * (1 + r.var95_month / 100))
    text = danhmuc.report_text(r)
    assert "các mã bù trừ nhau giúp bớt" in text and wording.check(text) == [] and wording.DISCLAIMER in text


def test_concentrated_portfolio_warnings(store):
    r = PF.analyse([U.Holding("AAA", 1000), U.Holding("AAC", 1000)], store)
    assert r.avg_corr == pytest.approx(1.0) and r.pairs[0][:2] == ("AAA", "AAC")
    assert r.var95_month == pytest.approx(r.var_undiversified, abs=1e-6)  # cùng một đường giá: không bù trừ
    joined = " ".join(r.warnings)
    assert "AAC chiếm 60%" in joined and "Ngành Ngân hàng chiếm 100%" in joined and "lên xuống cùng nhau" in joined
    assert "0,99" in joined or "1,00" in joined


def test_short_history_missing_and_illiquid(store):
    r = PF.analyse(
        [U.Holding("AAA", 100), U.Holding("NEW", 100), U.Holding("ILL", 100_000), U.Holding("ZZZ", 5)], store
    )
    assert r.missing == ["ZZZ"] and r.short_history == ["NEW"] and r.var95_month is None
    assert any("ILL thanh khoản thấp" in w for w in r.warnings)
    text = danhmuc.report_text(r)
    assert "NEW chưa đủ 1 năm" in text and "ZZZ" in text and wording.check(text) == []


def test_single_and_empty(store):
    r = PF.analyse([U.Holding("AAA", 10)], store)
    assert r.avg_corr is None and any("chỉ có 1 mã" in w for w in r.warnings)
    assert PF.analyse([], store) is None
    assert PF.analyse([U.Holding("ZZZ", 1)], store) is None
