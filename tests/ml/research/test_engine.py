import numpy as np
import pandas as pd
import pytest

from ml.common import research_log
from ml.common.leakage import point_in_time_violations
from ml.research import engine
from ml.research.engine import Ctx, Factor
from ml.research.factors import FACTORS

DATES = pd.bdate_range("2011-01-03", "2016-12-30")


def _panel(n: int = 60, signal: float = 0.0015, seed: int = 0) -> tuple[pd.DataFrame, pd.Series]:
    """Mỗi mã một mức trôi riêng, cố định → mã tăng trong quá khứ tiếp tục tăng (momentum có thật)."""
    rng = np.random.default_rng(seed)
    mu = rng.normal(0, signal, n)
    rows = []
    for k in range(n):
        r = mu[k] + rng.normal(0, 0.02, len(DATES))
        rows.append(
            pd.DataFrame(
                {
                    "date": DATES,
                    "ticker": f"T{k:03d}",
                    "close": 20 * np.cumprod(1 + r),
                    "value": 10e9 * (1 + k / n),
                    "at_ceiling": pd.array([False] * len(DATES), dtype="boolean"),
                    "at_floor": pd.array([False] * len(DATES), dtype="boolean"),
                }
            )
        )
    idx = pd.Series(1000 * np.cumprod(1 + rng.normal(0, 0.01, len(DATES))), index=DATES)
    return pd.concat(rows, ignore_index=True), idx


def _fund(panel: pd.DataFrame, seed: int = 3) -> pd.DataFrame:
    """BCTC quý giả: công bố 30 ngày sau cuối quý, dùng từ phiên sau đó."""
    rng = np.random.default_rng(seed)
    rows = []
    for t in sorted(panel["ticker"].unique()):
        px = panel[panel["ticker"] == t].set_index("date")["close"]
        for pe in pd.date_range("2010-03-31", "2016-09-30", freq="QE"):
            pub = pe + pd.Timedelta(days=30)
            adj = float(px[:pe].iloc[-1]) if len(px[:pe]) else np.nan
            rows.append(
                {
                    "ticker": t,
                    "ctype": "general",
                    "year": pe.year,
                    "quarter": pe.quarter,
                    "period_end": pe,
                    "published_date": pub,
                    "known_from": DATES[DATES.searchsorted(pub, side="right")] if pub < DATES[-1] else pd.NaT,
                    "ttm_profit": rng.normal(1e11, 5e10),
                    "ttm_revenue": abs(rng.normal(1e12, 2e11)),
                    "ttm_gross": abs(rng.normal(2e11, 5e10)),
                    "equity": abs(rng.normal(1e12, 2e11)),
                    "avg_equity": abs(rng.normal(1e12, 2e11)),
                    "borrowings": abs(rng.normal(5e11, 2e11)),
                    "roe_std8": abs(rng.normal(0.02, 0.01)),
                    "sue": rng.normal(),
                    "shares": 1e8,
                    "mcap_pe": adj * 1e8,
                    "adj_pe": adj,
                }
            )
    return pd.DataFrame(rows)


def _sectors(panel: pd.DataFrame) -> dict[str, str]:
    names = sorted(panel["ticker"].unique())
    return {t: f"S{i % 2}" for i, t in enumerate(names)}


@pytest.fixture(scope="module")
def ctx():
    panel, idx = _panel()
    return Ctx.from_panel(panel, idx, fund=_fund(panel), sectors=_sectors(panel))


KW = {"start": "2012-06-01", "min_names": 30}


def test_factor_requires_hypothesis():
    with pytest.raises(ValueError):
        Factor("x", "g", "ngắn", 1, lambda c: c.px)
    with pytest.raises(ValueError):
        Factor("x", "g", "Giả thuyết đủ dài để được chấp nhận ở đây", 0, lambda c: c.px)


def test_real_signal_passes_and_noise_fails(ctx):
    mom = Factor("mom", "đà giá", "Mã tăng trong 12 tháng tiếp tục tăng hơn mã khác", 1,
                 lambda c: c.px.shift(21) / c.px.shift(252) - 1)  # fmt: skip
    res = engine.run_factor(mom, ctx, **KW)
    assert res.gates["ic"] and res.gates["years"] and res.gates["halves"]
    assert res.metrics()["ic_mean"] > 0.1
    rng = np.random.default_rng(5)

    def random_scores(c):
        return pd.DataFrame(rng.normal(size=c.px.shape), index=c.px.index, columns=c.px.columns)

    noise = Factor("noise", "thử", "Điểm ngẫu nhiên không dự báo được gì cả", 1, random_scores)
    res2 = engine.run_factor(noise, ctx, **KW)
    assert not res2.passed
    assert abs(res2.metrics()["ic_mean"]) < 0.03


def test_direction_flips_sign(ctx):
    rev = Factor("rev", "thử", "Mã tăng trong 12 tháng sẽ tăng kém hơn (ngược chiều)", -1,
                 lambda c: c.px.shift(21) / c.px.shift(252) - 1)  # fmt: skip
    res = engine.run_factor(rev, ctx, **KW)
    assert res.metrics()["ic_mean"] < -0.1 and not res.gates["ic"]


def test_holdout_is_never_touched(ctx):
    f = FACTORS[0]
    res = engine.run_factor(f, ctx, **KW)
    hs = pd.Timestamp("2016-07-01")
    assert res.params["end"] == "2016-07-01"
    last = res.samples["date"].max()
    i = ctx.cal.get_loc(last)
    assert ctx.cal[i + 21] < hs  # nhãn của kỳ cuối biết trước holdout
    assert res.samples["date"].min() >= pd.Timestamp(KW["start"])
    dates = sorted(res.samples["date"].unique())
    gaps = {ctx.cal.get_loc(b) - ctx.cal.get_loc(a) for a, b in zip(dates, dates[1:], strict=False)}
    assert gaps == {21}  # kỳ không chồng lấn


def test_rebalance_dates():
    cal = pd.bdate_range("2024-01-01", periods=100)
    d = engine.rebalance_dates(cal, cal[10], cal[80], 21)
    assert list(d) == [cal[10], cal[31], cal[52]]  # 52 + 21 = 73 < 80; 73 + 21 = 94 ≥ 80


@pytest.mark.parametrize("f", FACTORS, ids=lambda f: f.name)
def test_every_factor_is_point_in_time(f):
    panel, idx = _panel(n=8)
    fund, sectors = _fund(panel), _sectors(panel)
    panel = panel[panel["date"] < "2013-06-30"]
    sub_idx = idx[idx.index < "2013-06-30"]

    def build(raw: pd.DataFrame) -> pd.DataFrame:
        last = raw["date"].max()
        # BCTC chỉ gồm các quý đã biết tới ngày cuối của dữ liệu cắt — giá trị trước đó không được đổi
        known = fund[fund["known_from"] <= last]
        c = Ctx.from_panel(raw, sub_idx[sub_idx.index <= last], fund=known, sectors=sectors)
        return f.compute(c).stack().rename("f").rename_axis(["date", "ticker"]).reset_index()

    bad = point_in_time_violations(build, panel, ["2012-09-28", "2012-11-02", "2013-03-29"])
    assert bad.empty, bad


def test_every_factor_produces_values(ctx):
    for f in FACTORS:
        v = f.compute(ctx)
        assert v.shape == ctx.px.shape, f.name
        assert v.iloc[-1].notna().mean() > 0.9, f.name


def test_study_logs_and_writes_report(ctx):
    res = engine.study(FACTORS[0], ctx, **KW)
    log = research_log.runs(kind="factor", name=FACTORS[0].name)
    assert len(log) == 1 and log["notes"].iloc[0] == FACTORS[0].hypothesis
    md = engine.report(res, trials=1)
    assert "Giả thuyết (viết trước khi chạy)" in md and "Theo năm" in md
    assert ("ĐẠT" in md) and ("2013" in md)


def test_summary_from_log_without_rerun(ctx):
    from ml.research.__main__ import summary

    with pytest.raises(ValueError):
        summary()
    for f in FACTORS[:2]:
        engine.study(f, ctx, **KW)
    engine.study(FACTORS[0], ctx, **KW)
    md = summary()
    assert f"`{FACTORS[0].name}`" in md and f"`{FACTORS[1].name}`" in md
    row = next(line for line in md.splitlines() if f"`{FACTORS[0].name}`" in line)
    assert row.rstrip(" |").endswith("2")  # đã thử 2 lần
