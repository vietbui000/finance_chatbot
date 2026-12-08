"""Xếp hạng bản 0 (ml/ranking.py): cùng công thức cho lịch sử và ảnh chụp hằng ngày, không nhìn trước."""

import numpy as np
import pandas as pd
import pytest

from features import market as M
from ml import ranking
from ml.common.leakage import default_cutoffs, point_in_time_violations
from ml.research.engine import Ctx


def _ctx(panel: pd.DataFrame) -> Ctx:
    p = panel.rename(columns={"adj_close": "close"})
    dates = pd.DatetimeIndex(sorted(p["date"].unique()))
    return Ctx.from_panel(p, pd.Series(1000.0, index=dates))


def _snap(n=40, **cols) -> pd.DataFrame:
    base = {
        "ticker": [f"T{i:02d}" for i in range(n)],
        "active": True,
        "avg_value_20": 10e9,
        "signal_universe": True,
        "vol60": np.linspace(0.01, 0.05, n),  # T00 dao động thấp nhất
        "dist_52w_high": np.linspace(1.0, 0.5, n),  # T00 ở đỉnh
    }
    return pd.DataFrame({**base, **cols})


def test_add_score_orders_and_filters():
    snap = _snap()
    snap.loc[39, "signal_universe"] = False  # ngoài nhóm thanh khoản
    snap.loc[38, "vol60"] = np.nan  # thiếu một yếu tố
    out = ranking.add_score(snap)
    assert out.loc[0, "score_rank"] == 1 and out.loc[0, "score_v0"] == 100.0
    assert out.loc[37, "score_rank"] == 38  # tệ nhất cả hai yếu tố trong số còn xếp
    assert out.loc[[38, 39], "score_v0"].isna().all() and out.loc[[38, 39], "score_rank"].isna().all()
    # hai yếu tố ngược chiều nhau → điểm bằng nhau
    mixed = ranking.add_score(_snap(dist_52w_high=np.linspace(0.5, 1.0, 40)))
    assert mixed["score_v0"].nunique() == 1
    assert ranking.add_score(_snap(n=20))["score_v0"].isna().all()  # < 30 mã: không xếp hạng
    assert ranking.add_score(_snap().drop(columns=["vol60"]))["score_v0"].isna().all()


def test_snapshot_score_equals_history_score(panel):
    """Điểm trong bot (ảnh chụp, features/market.py) phải trùng điểm đã kiểm chứng (lịch sử, ml/ranking.scores)."""
    hist = ranking.scores(_ctx(panel)).iloc[-1].dropna()
    rows = []
    for t, g in panel.groupby("ticker"):
        g = g.sort_values("date")
        close = pd.Series(g["adj_close"].to_numpy(), index=pd.to_datetime(g["date"]))
        rows.append({"ticker": t, "active": True, "avg_value_20": 10e9, **M.signal_metrics(close, g["value"])})
    snap = ranking.add_score(M.add_signals(pd.DataFrame(rows)))
    got = snap.set_index("ticker")["score_v0"]
    assert len(hist) == 40
    assert got.loc[hist.index].to_numpy() == pytest.approx(hist.round(1).to_numpy())


def test_scores_are_point_in_time(panel):
    raw = panel[panel["date"] >= "2021-01-01"]

    def build(r):
        s = ranking.scores(_ctx(r))
        return s.stack().rename("score").rename_axis(["date", "ticker"]).reset_index()

    assert point_in_time_violations(build, raw, default_cutoffs(raw["date"])).empty


def test_scores_need_liquidity(panel):
    p = panel.copy()
    p.loc[p["ticker"] == "T000", "value"] = 1e9  # dưới 5 tỷ/phiên
    s = ranking.scores(_ctx(p))
    assert s["T000"].isna().all() and s.iloc[-1].notna().sum() == 39
