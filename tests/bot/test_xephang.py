"""/xephang — xếp hạng thử nghiệm (bản 0)."""

import numpy as np
import pandas as pd
import pytest

from bot import wording
from bot.handlers import xephang
from bot.services import ranking as RK
from bot.services import signals as SG
from core import paths
from core.storage import LocalStorage

SECTORS = ["Ngân hàng", "Bất động sản", "Công nghệ Thông tin", "Hàng & Dịch vụ Công nghiệp"]


@pytest.fixture
def store(tmp_path):
    n = 40
    snap = pd.DataFrame(
        {
            "ticker": [f"M{i:02d}" for i in range(n)] + ["LOW"],
            "sector": [SECTORS[i % 4] for i in range(n)] + ["Ngân hàng"],
            "date": pd.Timestamp("2026-12-08"),
            "close": 25_000.0,
            "active": True,
            "avg_value_20": [10e9] * n + [1e9],
            "vol60": list(np.linspace(0.01, 0.05, n)) + [0.01],
            "dist_52w_high": list(np.linspace(1.0, 0.5, n)) + [1.0],
            "max_ret_1m": 0.03,
            "value_surge": 1.0,
            "ep": 0.05,
        }
    )
    from features import market as M
    from ml import ranking

    st = LocalStorage(tmp_path)
    st.write_parquet(paths.FEATURES_TICKERS, ranking.add_score(M.add_signals(snap)))
    return st


def test_build_top_ten(store):
    r = RK.build(storage=store)
    assert r.universe == 40 and r.sector is None and not r.candidates
    assert [x.ticker for x in r.lines] == [f"M{i:02d}" for i in range(10)]
    first = r.lines[0]
    assert first.rank == 1 and first.score == 100.0
    assert first.vol_pct == pytest.approx(1.0) and first.from_high_pct == pytest.approx(0.0)
    assert "LOW" not in {x.ticker for x in r.lines}  # thanh khoản thấp: không xếp


def test_sector_filter_and_matching(store):
    r = RK.build("ngan hang", storage=store)
    assert r.sector == "Ngân hàng"
    assert [x.ticker for x in r.lines][:3] == ["M00", "M04", "M08"]
    assert [x.rank for x in r.lines][:3] == [1, 5, 9]
    assert RK.match_sector("Công nghệ thông tin", SECTORS) == ["Công nghệ Thông tin"]
    amb = RK.build("dịch vụ", storage=store)  # "Hàng & Dịch vụ Công nghiệp" chỉ một → khớp
    assert amb.sector == "Hàng & Dịch vụ Công nghiệp"
    many = RK.build("n", storage=store)
    assert many.candidates and many.matched and not many.lines
    none = RK.build("thủy sản", storage=store)
    assert not none.matched and sorted(none.candidates) == sorted(SECTORS)


def test_no_scores_yet(tmp_path):
    st = LocalStorage(tmp_path)
    assert RK.build(storage=st) is None
    st.write_parquet(paths.FEATURES_TICKERS, pd.DataFrame([{"ticker": "FPT", "active": True}]))
    assert RK.build(storage=st) is None


def test_texts_are_clean(store):
    for q in (None, "ngân hàng"):
        text = xephang.ranking_text(RK.build(q, storage=store))
        assert wording.check(text) == [] and len(text) < 4096
        assert "Xếp hạng thử nghiệm" in text and "không</b> phải dự báo" in text
        assert "+15,7%/năm" in text and "top 10 +2,9%" in text and "&#x27;" not in text
    r = RK.build("ngân hàng", storage=store)
    assert "(hạng 5 toàn bảng)" in xephang.ranking_text(r)
    assert "/xephang Ngân hàng" in xephang.candidates_text("x", RK.build("thủy sản", storage=store))


def test_flagged_signal_shown(store):
    snap = store.read_parquet(paths.FEATURES_TICKERS)
    snap.loc[snap["ticker"] == "M00", "bad_pct_max_ret_1m"] = 95.0
    store.write_parquet(paths.FEATURES_TICKERS, snap)
    r = RK.build(storage=store)
    label = SG.BY_KEY["max_ret_1m"].label
    assert r.lines[0].flagged == [label]
    assert f"⚠️ {label}" in xephang.ranking_text(r)
