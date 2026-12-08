"""Dấu hiệu thống kê (GĐ 7) trong /kiemtra và /tongquan."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from bot import wording
from bot.handlers import kiemtra, tongquan
from bot.services import checklist as CL
from bot.services import overview as OV
from bot.services import signals as SG
from core import paths
from features import market as M
from tests.bot.test_overview import store  # noqa: F401 — fixture dùng lại


def _row(**pcts):
    row = {"ticker": "FPT", "active": True, "rank_3m": 50.0, "ret_3m": 1.0, "signal_universe": True}
    for s in SG.SIGNALS:
        row[f"bad_pct_{s.key}"] = pcts.get(s.key, 40.0)
    return row


def test_assess():
    assert not SG.assess(None).applicable
    assert not SG.assess({**_row(vol60=95.0), "signal_universe": False}).applicable
    a = SG.assess(_row())
    assert a.applicable and a.flagged == [] and a.checked == 5
    a = SG.assess(_row(max_ret_1m=85.0, vol60=80.0, ep=np.nan))
    assert [s.key for s in a.flagged] == ["vol60", "max_ret_1m"]  # theo thứ tự chênh lệch lịch sử
    assert a.checked == 4


def test_signal_texts_are_clean_and_consistent():
    for s in SG.SIGNALS:
        assert s.gap > 0.9  # chỉ giữ dấu hiệu có chênh lệch rõ
        assert wording.check(f"{s.label} — {s.meaning}. {s.evidence()}") == []
        assert s.meaning[0].isupper() and "'" not in s.meaning  # câu riêng; nháy đơn bị escape thành &#x27;
        assert s.key in M.SIGNAL_METRICS
    from ml.research.factors import BY_NAME

    assert {s.factor for s in SG.SIGNALS} <= set(BY_NAME)
    assert SG.SIGNALS == tuple(sorted(SG.SIGNALS, key=lambda s: -s.gap))


def test_add_signals_ranks_only_research_universe():
    n = 40
    snap = pd.DataFrame(
        {
            "ticker": [f"T{i:02d}" for i in range(n + 2)],
            "active": [True] * n + [True, False],
            "avg_value_20": [10e9] * n + [1e9, 10e9],  # 2 mã cuối: thanh khoản thấp / ngừng giao dịch
            "vol60": list(np.linspace(0.01, 0.05, n)) + [0.2, 0.2],
            "max_ret_1m": 0.03,
            "value_surge": 1.0,
            "dist_52w_high": list(np.linspace(0.5, 1.0, n)) + [0.1, 0.1],
            "ep": np.nan,
        }
    )
    out = M.add_signals(snap)
    assert out["signal_universe"].tolist() == [True] * n + [False, False]
    assert out["bad_pct_vol60"].iloc[n - 1] == 100.0 and out["bad_pct_vol60"].iloc[0] == 2.5
    assert out["bad_pct_dist_52w_high"].iloc[0] == 100.0  # xa đỉnh nhất = xấu nhất
    assert out["bad_pct_vol60"].iloc[n:].isna().all()
    assert out["bad_pct_ep"].isna().all()  # không có dữ liệu → không xếp
    few = M.add_signals(snap.head(20))
    assert few["bad_pct_vol60"].isna().all()  # < 30 mã: không chia nhóm


def test_signal_metrics_match_research_definitions():
    """Chỉ số hiển thị cho người dùng phải tính giống hệt yếu tố đã nghiên cứu."""
    from ml.research.engine import Ctx
    from ml.research.factors import BY_NAME

    rng = np.random.default_rng(0)
    dates = pd.bdate_range("2023-01-02", periods=400)
    close = 20 * np.cumprod(1 + rng.normal(0, 0.02, len(dates)))
    value = rng.uniform(5e9, 20e9, len(dates))
    panel = pd.DataFrame({"date": dates, "ticker": "AAA", "close": close, "value": value})
    ctx = Ctx.from_panel(panel, pd.Series(1000.0, index=dates))
    got = M.signal_metrics(pd.Series(close, index=dates), pd.Series(value))
    for key, factor in (("vol60", "low_vol"), ("max_ret_1m", "max_ret_1m"), ("dist_52w_high", "dist_52w_high"),
                        ("value_surge", "value_surge")):  # fmt: skip
        want = BY_NAME[factor].compute(ctx)["AAA"].iloc[-1]
        assert got[key] == pytest.approx(want, rel=1e-9), key


def test_overview_tip_and_checklist_item(store, monkeypatch):  # noqa: F811
    monkeypatch.setattr(OV.tickers, "sector_of", lambda t: "Công nghệ Thông tin")
    store.write_parquet(paths.FEATURES_TICKERS, pd.DataFrame([_row(vol60=92.0, value_surge=85.0)]))
    o = OV.build("FPT", store, today=date(2026, 12, 8))
    assert [s.key for s in o.signals.flagged] == ["vol60", "value_surge"]
    assert any(t.startswith("Thống kê: dao động") for t in o.tips) and "dauhieu" in o.terms
    text = tongquan.overview_text(o)
    assert "nhóm 20% mạnh nhất" in text and "và 1 dấu hiệu khác" in text
    assert wording.check(text) == [] and len(text) < 4096

    cl = CL.build("FPT", store, today=date(2026, 12, 8))
    item = {i.title: i for i in cl.items}["Thống kê"]
    assert item.status == CL.WARN and "-1,5%/tháng" in item.detail  # 2 dấu hiệu: ⚠️
    store.write_parquet(paths.FEATURES_TICKERS, pd.DataFrame([_row(vol60=92.0, value_surge=85.0, ep=99.0)]))
    assert {i.title: i for i in CL.build("FPT", store, today=date(2026, 12, 8)).items}["Thống kê"].status == CL.BAD
    assert wording.check(kiemtra.checklist_text(cl)) == []


def test_checklist_statistics_ok_and_not_applicable(store, monkeypatch):  # noqa: F811
    monkeypatch.setattr(OV.tickers, "sector_of", lambda t: "Công nghệ Thông tin")
    store.write_parquet(paths.FEATURES_TICKERS, pd.DataFrame([_row()]))
    item = {i.title: i for i in CL.build("FPT", store, today=date(2026, 12, 8)).items}["Thống kê"]
    assert item.status == CL.OK and "5 dấu hiệu" in item.detail
    store.write_parquet(paths.FEATURES_TICKERS, pd.DataFrame([{**_row(vol60=99.0), "signal_universe": False}]))
    o = OV.build("FPT", store, today=date(2026, 12, 8))
    assert not o.signals.applicable and not any(t.startswith("Thống kê") for t in o.tips)
    item = {i.title: i for i in CL.build("FPT", store, today=date(2026, 12, 8)).items}["Thống kê"]
    assert item.status == CL.INFO


def test_pe_tip_not_repeated_when_ep_signal_flagged():
    from bot.services import financials as fin

    fs = fin.FinancialSnapshot.__new__(fin.FinancialSnapshot)
    object.__setattr__(fs, "pe", 40.0)
    object.__setattr__(fs, "profit_ttm", 1.0)
    base = OV.Overview.__new__(OV.Overview)
    base.__dict__.update(
        trading_status_news=False, risk=None, financial=fs, market=None, ticker="VIC",
        signals=SG.Assessment(True, [], 5),
    )  # fmt: skip
    assert any("P/E 40" in x for x in OV.tips(base))
    base.signals = SG.Assessment(True, [SG.BY_KEY["ep"]], 5)
    tips = OV.tips(base)
    assert not any("P/E 40" in x for x in tips) and tips[0].startswith("Thống kê: E/P")
