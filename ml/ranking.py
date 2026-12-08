"""Xếp hạng bản 0 (ARCHITECTURE §9.5) → /xephang — **thử nghiệm**, chưa phải model.

Điểm = trung bình thứ hạng phần trăm (0–100) của các yếu tố **đã đạt** kiểm chứng ở `ml/research` (GĐ 7),
trong nhóm mã đủ thanh khoản (GTGD TB 20 phiên ≥ 5 tỷ) và có giao dịch ở phiên tính điểm:
- `low_vol`: dao động 60 phiên thấp → điểm cao;
- `dist_52w_high`: giá gần đỉnh 52 tuần → điểm cao.
Cách kết hợp (trung bình đều, không tối ưu trọng số) cố định trước khi kiểm chứng; mã thiếu một yếu tố → không xếp.

Hai nơi dùng cùng một công thức:
- `scores(ctx)`: lịch sử phiên × mã — kiểm chứng bằng `python -m ml.ranking evaluate` (danh mục top 10, cân lại mỗi
  tuần, sau phí, theo năm; ghi nhật ký `model/ranking_v0` và báo cáo `reports/research/ranking_v0/`).
- `add_score(snap)`: ảnh chụp phiên gần nhất (`features/market.py`, task `build_market`) → cột `score_v0`, `score_rank`.

Bản 0 giữ nhãn "thử nghiệm" cho tới khi có model khung 1 tháng qua cổng đánh giá (GĐ 9).
"""

from __future__ import annotations

import argparse
import logging
from datetime import datetime

import numpy as np
import pandas as pd

from core import paths
from core.calendar import TZ
from core.storage import get_storage
from ml.common import dataset as ds
from ml.common import research_log
from ml.common.backtest import simulate
from ml.common.validation import holdout_start
from ml.research import engine
from ml.research.engine import Ctx, Factor
from ml.research.factors import BY_NAME

log = logging.getLogger(__name__)

VERSION = "v0"
NAME = "ranking_v0"
MIN_VALUE = 5e9  # như nghiên cứu yếu tố
MIN_NAMES = 30  # ít mã hơn → không xếp hạng phiên đó
TOP_N = 10
REBALANCE = 5  # cân lại mỗi tuần (ARCHITECTURE §9.5)
# (yếu tố ml/research, cột ảnh chụp features/market.py, chiều: +1 giá trị cao = điểm cao)
COMPONENTS: tuple[tuple[str, str, int], ...] = (
    ("low_vol", "vol60", -1),
    ("dist_52w_high", "dist_52w_high", 1),
)


def _combine(ranks: list[pd.DataFrame | pd.Series]) -> pd.DataFrame | pd.Series:
    """Trung bình đều; thiếu một thành phần → NaN."""
    total = ranks[0].copy()
    for r in ranks[1:]:
        total = total + r
    return total / len(ranks)


def scores(ctx: Ctx, min_value: float = MIN_VALUE) -> pd.DataFrame:
    """Điểm bản 0 mỗi phiên × mã (0–100, cao = tốt hơn theo các yếu tố đã kiểm chứng)."""
    ok = ctx.liquid(min_value) & ctx.close.notna()
    ranks = []
    for factor, _col, sign in COMPONENTS:
        x = (BY_NAME[factor].compute(ctx) * sign).where(ok)
        ranks.append(x.rank(axis=1, pct=True, method="average") * 100)
    out = _combine(ranks)
    return out.where(out.notna().sum(axis=1) >= MIN_NAMES, axis=0)


def add_score(snap: pd.DataFrame, min_value: float = MIN_VALUE) -> pd.DataFrame:
    """Thêm `score_v0` (0–100) và `score_rank` (1 = điểm cao nhất) cho mã đủ thanh khoản ở phiên gần nhất."""
    snap = snap.copy()
    if "signal_universe" in snap:
        uni = snap["signal_universe"].astype(bool)
    else:
        uni = snap["active"].astype(bool) & (snap["avg_value_20"] >= min_value)
    snap["score_v0"] = np.nan
    snap["score_rank"] = pd.array([pd.NA] * len(snap), dtype="Int64")
    if not all(col in snap for _f, col, _s in COMPONENTS):
        return snap
    ranks = [(snap.loc[uni, col] * sign).rank(pct=True, method="average") * 100 for _f, col, sign in COMPONENTS]
    s = _combine(ranks).dropna()
    if len(s) < MIN_NAMES:
        return snap
    snap.loc[s.index, "score_v0"] = s.round(1)
    snap.loc[s.index, "score_rank"] = s.rank(ascending=False, method="min").astype(int)
    return snap


RANK_V0 = Factor(
    NAME,
    "xếp hạng",
    "Trung bình đều thứ hạng của hai yếu tố đã đạt (dao động thấp, gần đỉnh 52 tuần) xếp mã tốt hơn từng yếu tố "
    "riêng lẻ hoặc ít nhất không kém: hai yếu tố đo hai điều khác nhau (rủi ro, đà giá) nên kết hợp giúp ổn định hơn.",
    1,
    scores,
)


# ---------- kiểm chứng ----------
def _weekly(score: pd.DataFrame, prices: pd.DataFrame, start, end, top_n: int = TOP_N) -> tuple[dict, pd.Series]:
    s = score.loc[(score.index >= pd.Timestamp(start)) & (score.index < end)]
    long = s.stack().rename("score").rename_axis(["date", "ticker"]).reset_index()
    bt = simulate(long, prices, top_n=top_n, rebalance_every=REBALANCE, min_value=MIN_VALUE)
    return bt.summary(), bt.by_year()["total_return"]


def _index_returns(ctx: Ctx, start, end) -> tuple[float, pd.Series]:
    s = ctx.index_close[(ctx.index_close.index >= pd.Timestamp(start)) & (ctx.index_close.index < end)].dropna()
    annual = float((s.iloc[-1] / s.iloc[0]) ** (252 / (len(s) - 1)) - 1)
    by_year = s.groupby(s.index.year).apply(lambda g: g.iloc[-1] / g.iloc[0] - 1)
    return annual, by_year


def evaluate(ctx: Ctx, start: str = engine.RESEARCH_START) -> dict:
    """Kiểm chứng bản 0 trên dữ liệu trước holdout: tiêu chí chuẩn của yếu tố (kỳ 21 phiên) + danh mục top 10 cân lại
    mỗi tuần sau phí, so với chia đều, VN-Index và từng yếu tố thành phần. Ghi nhật ký + báo cáo."""
    end = holdout_start(ctx.cal)
    res = engine.run_factor(RANK_V0, ctx, start=start, end=end)

    window = ctx.panel[(ctx.panel["date"] >= pd.Timestamp(start)) & (ctx.panel["date"] < end)]
    prices = pd.concat([window, ds.tradable(window)], axis=1).rename(columns={"close": "adj_close"})
    ok = ctx.liquid(MIN_VALUE) & ctx.close.notna()
    rows, years = {}, {}
    rows["Xếp hạng bản 0"], years["bản 0"] = _weekly(scores(ctx), prices, start, end)
    for factor, _col, sign in COMPONENTS:
        one = (BY_NAME[factor].compute(ctx) * sign).where(ok)
        rows[f"chỉ `{factor}`"], years[factor] = _weekly(one, prices, start, end)
    rows["Chia đều mọi mã đủ thanh khoản"], years["chia đều"] = _weekly(
        ok.astype(float).where(ok), prices, start, end, top_n=10_000
    )
    vn_annual, years["VN-Index"] = _index_returns(ctx, start, end)

    table = pd.DataFrame(
        {
            name: {
                "lợi suất năm": m.get("annual_return"),
                "Sharpe": m.get("sharpe"),
                "sụt giảm lớn nhất": m.get("max_drawdown"),
                "vòng quay/năm": m.get("annual_turnover"),
            }
            for name, m in rows.items()
        }
    ).T
    by_year = pd.DataFrame(years)
    weekly = rows["Xếp hạng bản 0"]
    bench = rows["Chia đều mọi mã đủ thanh khoản"]
    beats = by_year["bản 0"] - by_year["chia đều"]
    metrics = {
        **res.metrics(),
        "weekly_annual": weekly.get("annual_return"),
        "weekly_sharpe": weekly.get("sharpe"),
        "weekly_max_drawdown": weekly.get("max_drawdown"),
        "weekly_turnover": weekly.get("annual_turnover"),
        "weekly_benchmark_annual": bench.get("annual_return"),
        "weekly_years_beat": float((beats.dropna() > 0).mean()),
        "vnindex_annual": vn_annual,
    }
    params = {**res.params, "rebalance": REBALANCE, "components": [c[0] for c in COMPONENTS]}
    research_log.log_run("model", NAME, version=VERSION, params=params, metrics=metrics, notes=RANK_V0.hypothesis)
    trials = research_log.trial_count(NAME, kind="model")
    vn_txt, beat_txt = engine._fmt(vn_annual, pct=True), engine._fmt(metrics["weekly_years_beat"], pct=True)
    text = (
        engine.report(res, trials).replace("# Yếu tố", "# Xếp hạng", 1)
        + f"""
## Danh mục top {TOP_N}, cân lại mỗi {REBALANCE} phiên, sau phí ({params["start"]} → trước {params["end"]})

Cùng quy tắc với nghiên cứu yếu tố: khớp giá đóng cửa phiên sau ngày tính điểm, T+2, không mua mã trắng bên bán,
GTGD TB 20 phiên ≥ {MIN_VALUE / 1e9:g} tỷ, phí + trượt giá + thuế.
VN-Index là chỉ số giá (chưa gồm cổ tức), chỉ để tham chiếu: {vn_txt}/năm cùng kỳ.
Bản 0 hơn chia đều ở {beat_txt} số năm.

{engine._table(table, pct={"lợi suất năm", "sụt giảm lớn nhất"}, index_name="danh mục")}

### Theo năm

{engine._table(by_year, pct=set(by_year.columns), index_name="năm")}
"""
    )
    key = research_log.write_report(NAME, text)
    log.info(
        "%s: IC %.3f (t %.1f); top %d tuần %.1f%%/năm vs chia đều %.1f%%, VN-Index %.1f%% → %s",
        NAME,
        metrics["ic_mean"],
        metrics["ic_t"],
        TOP_N,
        (metrics["weekly_annual"] or np.nan) * 100,
        (metrics["weekly_benchmark_annual"] or np.nan) * 100,
        vn_annual * 100,
        key,
    )
    return metrics


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["evaluate", "today"])
    args = ap.parse_args(argv)
    setup_logging(to_file=False)
    if args.cmd == "evaluate":
        evaluate(Ctx.load())
        return
    snap = get_storage().read_parquet(paths.FEATURES_TICKERS)
    top = snap.dropna(subset=["score_v0"]).sort_values("score_rank").head(TOP_N)
    log.info("Top %d phiên %s:\n%s", TOP_N, f"{datetime.now(TZ):%d/%m/%Y}", top[["ticker", "score_v0", "sector"]])


if __name__ == "__main__":
    main()
