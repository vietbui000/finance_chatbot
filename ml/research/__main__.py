"""Chạy nghiên cứu yếu tố.

python -m ml.research list
python -m ml.research run mom_12_1 low_vol
python -m ml.research run --all              # mọi yếu tố + bảng tổng hợp reports/research/summary/{ngày}.md
python -m ml.research summary                # chỉ dựng lại bảng tổng hợp từ nhật ký
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime

import pandas as pd

from core import paths
from core.calendar import TZ
from core.storage import get_storage
from ml.common import dataset as ds
from ml.common import research_log
from ml.research import engine
from ml.research.factors import BY_NAME, FACTORS

log = logging.getLogger(__name__)


def _index_annual(start: str, end: str) -> str:
    try:
        idx = get_storage().read_parquet(paths.index_processed(ds.INDEX), columns=["date", "close"])
    except FileNotFoundError:
        return "—"
    s = pd.Series(idx["close"].to_numpy(float), index=pd.to_datetime(idx["date"]).dt.tz_localize(None)).sort_index()
    s = s[(s.index >= pd.Timestamp(start)) & (s.index < pd.Timestamp(end))]
    if len(s) < 2:
        return "—"
    return engine._fmt((s.iloc[-1] / s.iloc[0]) ** (252 / (len(s) - 1)) - 1, pct=True)


def summary(names: list[str] | None = None) -> str:
    """Bảng tổng hợp từ nhật ký — lần chạy gần nhất của mỗi yếu tố (không chạy lại: chạy lại là thêm một lần thử)."""
    runs = research_log.runs(kind="factor")
    if names is not None:
        runs = runs[runs["name"].isin(names)]
    if runs.empty:
        raise ValueError("Nhật ký chưa có lần chạy yếu tố nào")
    latest = runs.groupby("name").tail(1).set_index("name")
    trials = runs.groupby("name").size()
    order = [f.name for f in FACTORS if f.name in latest.index] + [n for n in latest.index if n not in BY_NAME]
    rows = []
    for name in order:
        m = json.loads(latest.loc[name, "metrics"])
        rows.append(
            {
                "yếu tố": f"`{name}`",
                "nhóm": BY_NAME[name].group if name in BY_NAME else "",
                "IC TB": m.get("ic_mean"),
                "t": m.get("ic_t"),
                "chênh lệch/kỳ": m.get("spread_mean"),
                "năm dương": m.get("spread_years_positive"),
                "top 10/năm": m.get("top10_annual"),
                "chia đều/năm": m.get("benchmark_annual"),
                **{g: m.get(f"gate_{g}") for g in ("ic", "years", "halves", "portfolio")},
                "kết quả": "**ĐẠT**" if m.get("passed") else "—",
                "lần thử": int(trials[name]),
            }
        )
    df = pd.DataFrame(rows).set_index("yếu tố")
    pct = {"chênh lệch/kỳ", "năm dương", "top 10/năm", "chia đều/năm"}
    p = json.loads(latest.iloc[0]["params"])
    vn = _index_annual(p["start"], p["end"])
    return (
        f"# Tổng hợp nghiên cứu yếu tố — {datetime.now(TZ):%d/%m/%Y}\n\n"
        f"{p['start']} → trước {p['end']} (holdout khoá), kỳ {p['horizon']} phiên, GTGD ≥ {p['min_value'] / 1e9:g} tỷ, "
        f"top {p['top_n']} so với chia đều mọi mã đủ thanh khoản (sau phí).\n"
        f"Tiêu chí: ic = IC > 0 và t ≥ {engine.GATE_T:g}; years = chênh lệch dương ≥ {engine.GATE_YEARS:.0%} số năm; "
        "halves = dương ở cả hai nửa; portfolio = top 10 sau phí hơn chia đều. "
        f"Mốc tham chiếu (không phải tiêu chí): VN-Index cùng kỳ {vn}/năm (chỉ số giá, chưa gồm cổ tức). "
        "Danh mục chia đều gồm các mã có điểm hợp lệ nên hơi khác nhau giữa các yếu tố. "
        "Chiều đã đảo theo giả thuyết: IC dương = đúng giả thuyết.\n\n"
        f"{engine._table(df.drop(columns=['nhóm']), pct=pct, index_name='yếu tố')}\n"
    )


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("summary", help="Bảng tổng hợp từ nhật ký (không chạy lại)")
    run = sub.add_parser("run")
    run.add_argument("names", nargs="*")
    run.add_argument("--all", action="store_true")
    args = ap.parse_args(argv)
    setup_logging(to_file=False)

    if args.cmd == "list":
        for f in FACTORS:
            log.info("%-14s %-12s đã thử %d lần", f.name, f.group, research_log.trial_count(f.name, kind="factor"))
        return
    if args.cmd == "summary":
        log.info("Tổng hợp: %s", research_log.write_report("summary", summary()))
        return
    factors = list(FACTORS) if args.all else [BY_NAME[n] for n in args.names]
    if not factors:
        ap.error("Chọn yếu tố hoặc --all")
    ctx = engine.Ctx.load()
    for f in factors:
        engine.study(f, ctx)
    if len(factors) > 1:
        key = research_log.write_report("summary", summary([f.name for f in factors]))
        log.info("Tổng hợp: %s", key)


if __name__ == "__main__":
    main()
