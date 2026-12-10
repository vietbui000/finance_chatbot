"""Thống kê tác động lịch sử theo loại sự kiện × độ lớn × thanh khoản (ARCHITECTURE §9.7, bước 3).

Đầu vào: `features/events/structured.parquet` (sự kiện có độ lớn, ml/event/magnitude.py) và
`features/events/news_car.parquet` (mọi tin theo loại tin v1, ml/event/event_study.py).
Đầu ra: `processed/event_stats.parquet` — bảng dài, mỗi dòng một nhóm × một cửa sổ CAR:

    source     structured | news
    kind       loại sự kiện (earnings, rights, …) hoặc loại tin (news_type)
    dim        chiều độ lớn ("all" = cả loại, không chia theo độ lớn)
    bucket     nhóm độ lớn (nhãn hiển thị; "tất cả" khi dim = "all")
    liq        nhóm thanh khoản theo GTGD TB 20 phiên trước tin: "all", "1–5 tỷ", "≥ 5 tỷ"
    window     cửa sổ CAR: m5_m1 (giá chạy trước tin), 0_1, 0_3, 0_20
    n, n_days  số sự kiện, số ngày 0 khác nhau
    mean, median, pos   CAR trung bình, trung vị, tỉ lệ dương
    ci_lo, ci_hi        khoảng tin cậy 95% của CAR trung bình — bootstrap **theo cụm ngày 0**
    abn_value, truncated   GTGD bất thường ngày 0 (trung vị), tỉ lệ chạm trần/sàn trong [0,+3]
    enough     n ≥ MIN_N; nhóm nhỏ hơn hiển thị “chưa đủ dữ liệu” (bot lùi về dòng dim = "all" của loại)

Chọn mẫu (giống kiểm tra hợp lý của ml/event/magnitude.py):
- mã có GTGD TB 20 phiên trước tin ≥ 1 tỷ (mã nhỏ hơn: giá ít ý nghĩa, CAR lệch phải);
- sự kiện có CAR của cửa sổ đang tính;
- tin/sự kiện **không trùng ngày 0** với tin khác của cùng mã (n_same_day = 1) — trừ KQKD từ BCTC: ngày công bố BCTC
  thường trùng tin khác của chính đợt công bố đó, bỏ đi thì mất phần lớn mẫu;
- giữ cả sự kiện chạm trần/sàn (bỏ thì đánh giá thấp tác động có hệ thống), báo tỉ lệ ở cột `truncated`.

Vì sao bootstrap theo cụm: sự kiện cùng ngày 0 (mùa KQKD, mùa chốt cổ tức) tương quan với nhau qua yếu tố ngành/quy
mô mà β thị trường không trừ hết; lấy mẫu từng sự kiện độc lập cho khoảng tin cậy hẹp hơn thực tế.

Loại tin `news` dựa trên phân loại v1 (luật từ khoá) chưa được chấm độ chính xác (pipelines/news_audit.py) — sai loại
làm loãng tác động về 0; ưu tiên dùng dòng `structured` khi có.

    python -m ml.event.stats              # thống kê từ hai bảng đã có
    python -m ml.event.stats --rebuild    # dựng lại event study + độ lớn trước (task rebuild_event_stats, CN)
"""

from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from core import paths
from core.storage import Storage, get_storage

log = logging.getLogger(__name__)

MIN_N = 30
MIN_VALUE = 1e9  # GTGD TB 20 phiên trước tin, đồng
LIQ_SPLIT = 5e9  # ranh giới nhóm thanh khoản (cùng ngưỡng 5 tỷ/phiên của /kiemtra, /xephang)
LIQ_LABELS = ("1–5 tỷ", "≥ 5 tỷ")
WINDOWS = ("m5_m1", "0_1", "0_3", "0_20")
N_BOOT = 1000
ALL = "tất cả"


@dataclass(frozen=True)
class Dim:
    """Cách chia một loại sự kiện theo độ lớn. `bins` trống → mỗi giá trị của `col` là một nhóm."""

    kind: str
    name: str
    col: str
    bins: tuple[float, ...] = ()
    labels: tuple[str, ...] = ()
    where: dict[str, str] = field(default_factory=dict)  # chỉ sự kiện có cột = giá trị (vd. nội bộ bán)

    def assign(self, ev: pd.DataFrame) -> pd.Series:
        """Nhãn nhóm cho từng sự kiện (NaN nếu không thuộc chiều này hoặc thiếu độ lớn)."""
        if self.col not in ev or any(c not in ev for c in self.where):
            return pd.Series(np.nan, index=ev.index, dtype=object)
        sel = ev["kind"] == self.kind
        for c, v in self.where.items():
            sel &= ev[c] == v
        x = ev[self.col].where(sel)
        if self.bins:
            out = pd.cut(x, bins=list(self.bins), labels=list(self.labels)).astype(object)
        else:
            out = x.astype(object)
        return out.where(sel & out.notna())


_INF = np.inf
_RATIO = ((0, 0.1, 0.3, 0.6, _INF), ("< 10%", "10–30%", "30–60%", "≥ 60%"))

DIMS: tuple[Dim, ...] = (
    Dim("earnings", "sue", "sue", (-_INF, -2, -0.5, 0.5, 2, _INF), ("≤ −2", "−2…−0,5", "−0,5…0,5", "0,5…2", "> 2")),
    Dim(
        "earnings",
        "growth",
        "growth",
        (-_INF, -0.3, 0, 0.2, 0.5, _INF),
        ("LN giảm > 30%", "LN giảm 0–30%", "LN tăng 0–20%", "LN tăng 20–50%", "LN tăng > 50%"),
    ),
    Dim("cash_dividend", "yield", "yield", (0, 0.02, 0.04, 0.07, _INF), ("< 2%", "2–4%", "4–7%", "≥ 7%")),
    Dim("stock_dividend", "ratio", "ratio", *_RATIO),
    Dim("bonus", "ratio", "ratio", *_RATIO),
    Dim("rights", "ratio", "ratio", *_RATIO),
    Dim("rights", "discount", "discount", (-_INF, 0, 0.3, 0.6, 1), ("≤ 0", "0–30%", "30–60%", "> 60%")),
    Dim("insider_trade", "dir_stage", "dir_stage"),
    Dim(
        "insider_trade",
        "sell_pct",
        "pct_shares",
        (0, 0.001, 0.01, 0.05, _INF),
        ("< 0,1%", "0,1–1%", "1–5%", "≥ 5%"),
        {"direction": "sell"},
    ),
    Dim(
        "insider_trade",
        "buy_pct",
        "pct_shares",
        (0, 0.001, 0.01, 0.05, _INF),
        ("< 0,1%", "0,1–1%", "1–5%", "≥ 5%"),
        {"direction": "buy"},
    ),
)

SAME_DAY_OK = {"earnings"}  # loại giữ cả sự kiện trùng ngày (xem docstring)


def _prepare_structured(ev: pd.DataFrame) -> pd.DataFrame:
    e = ev.copy()
    if "direction" in e:
        e["dir_stage"] = (e["direction"] + "/" + e["stage"].fillna("?")).where(e["direction"].notna())
    keep = e["kind"].isin(SAME_DAY_OK) | (e["n_same_day"] == 1)
    return e[keep]


def _prepare_news(ev: pd.DataFrame) -> pd.DataFrame:
    return ev[ev["n_same_day"] == 1].rename(columns={"news_type": "kind"})


def liquidity_group(value_20: pd.Series) -> pd.Series:
    """'1–5 tỷ' / '≥ 5 tỷ'; dưới MIN_VALUE hoặc không biết → NaN (không thống kê)."""
    v = pd.to_numeric(value_20, errors="coerce")
    out = pd.Series(np.where(v >= LIQ_SPLIT, LIQ_LABELS[1], LIQ_LABELS[0]), index=v.index, dtype=object)
    return out.where(v >= MIN_VALUE)


def cluster_ci(
    x: np.ndarray, cluster: np.ndarray, n_boot: int = N_BOOT, seed: int = 0, level: float = 0.95
) -> tuple[float, float]:
    """Khoảng tin cậy của trung bình `x` — bootstrap lấy lại cả cụm (mọi sự kiện cùng ngày 0 đi cùng nhau)."""
    if len(x) < 2:
        return np.nan, np.nan
    codes, _ = pd.factorize(cluster)
    sums = np.bincount(codes, weights=x)
    counts = np.bincount(codes).astype(float)
    k = len(sums)
    if k < 2:
        return np.nan, np.nan
    rng = np.random.default_rng(seed)
    means = np.empty(n_boot)
    step = max(1, 2_000_000 // k)  # giới hạn bộ nhớ: step × k chỉ số mỗi lượt
    for s in range(0, n_boot, step):
        idx = rng.integers(0, k, size=(min(step, n_boot - s), k))
        means[s : s + len(idx)] = sums[idx].sum(axis=1) / counts[idx].sum(axis=1)
    a = (1 - level) / 2
    lo, hi = np.quantile(means, [a, 1 - a])
    return float(lo), float(hi)


def _group_rows(g: pd.DataFrame, window: str, seed: int, n_boot: int) -> dict:
    car = g[f"car_{window}"].to_numpy(float)
    lo, hi = cluster_ci(car, g["day0"].to_numpy(), n_boot=n_boot, seed=seed)
    trunc = g["truncated"].astype("Float64") if "truncated" in g else pd.Series(dtype="Float64")
    return {
        "n": len(g),
        "n_days": g["day0"].nunique(),
        "mean": float(car.mean()),
        "median": float(np.median(car)),
        "pos": float((car > 0).mean()),
        "ci_lo": lo,
        "ci_hi": hi,
        "abn_value": float(g["abn_value"].median()) if "abn_value" in g else np.nan,
        "truncated": float(trunc.mean()) if trunc.notna().any() else np.nan,
    }


def _stats(ev: pd.DataFrame, source: str, dims: tuple[Dim, ...], n_boot: int, seed: int) -> list[dict]:
    """`ev` đã có cột kind, liq, day0, car_*; tính mọi nhóm (kind × dim × bucket × liq × window)."""
    labelled = [ev.assign(dim="all", bucket=ALL)]
    for d in dims:
        b = d.assign(ev)
        if b.notna().any():
            labelled.append(ev.assign(dim=d.name, bucket=b)[b.notna()])
    full = pd.concat(labelled, ignore_index=True)
    full = pd.concat([full, full.assign(liq="all")], ignore_index=True)

    rows: list[dict] = []
    for window in WINDOWS:
        w = full[full[f"car_{window}"].notna()]
        for (kind, dim, bucket, liq), g in w.groupby(["kind", "dim", "bucket", "liq"], sort=True):
            row = {"source": source, "kind": kind, "dim": dim, "bucket": str(bucket), "liq": liq, "window": window}
            rows.append(row | _group_rows(g, window, seed, n_boot))
    return rows


def compute(
    structured: pd.DataFrame | None,
    news: pd.DataFrame | None,
    *,
    n_boot: int = N_BOOT,
    seed: int = 0,
    dims: tuple[Dim, ...] = DIMS,
) -> pd.DataFrame:
    rows: list[dict] = []
    for source, ev, prep, ds in (
        ("structured", structured, _prepare_structured, dims),
        ("news", news, _prepare_news, ()),
    ):
        if ev is None or ev.empty:
            continue
        e = prep(ev)
        e = e.assign(liq=liquidity_group(e["value_20"]))
        e = e[e["liq"].notna() & e["day0"].notna()]
        rows += _stats(e, source, ds, n_boot, seed)
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    out["enough"] = out["n"] >= MIN_N
    return out.reset_index(drop=True)


def bucket_of(event: dict | pd.Series, dim: Dim) -> str | None:
    """Nhóm độ lớn của một sự kiện theo `dim` (cùng ranh giới với bảng thống kê) — để bot tra dòng tương ứng."""
    e = dict(event)
    if dim.col == "dir_stage" and "dir_stage" not in e and e.get("direction"):
        e["dir_stage"] = f"{e['direction']}/{e.get('stage') or '?'}"
    df = pd.DataFrame([{c: e.get(c) for c in {"kind", dim.col, *dim.where}}])
    if dim.bins:
        df[dim.col] = pd.to_numeric(df[dim.col], errors="coerce")
    b = dim.assign(df).iloc[0]
    return None if pd.isna(b) else str(b)


def build(storage: Storage | None = None, rebuild: bool = False) -> pd.DataFrame:
    st = storage or get_storage()
    if rebuild:
        from ml.event import event_study, magnitude

        news = event_study.build(st)
        structured = magnitude.build(st, news=news[[c for c in event_study.NEWS_COLUMNS if c in news]])
    else:
        structured = st.read_parquet(paths.EVENTS_STRUCTURED)
        news = st.read_parquet(paths.EVENTS_NEWS)
    out = compute(structured, news)
    st.write_parquet(paths.EVENT_STATS, out)
    log.info("%d dòng (%d nhóm đủ dữ liệu) → %s", len(out), int(out["enough"].sum()), paths.EVENT_STATS)
    return out


def summary(stats: pd.DataFrame, window: str = "0_3", liq: str = "all") -> pd.DataFrame:
    s = stats[(stats["window"] == window) & (stats["liq"] == liq)]
    cols = ["source", "kind", "dim", "bucket", "n", "mean", "ci_lo", "ci_hi", "median", "pos", "enough"]
    return s[cols].set_index(["source", "kind", "dim", "bucket"])


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rebuild", action="store_true", help="Dựng lại event study + độ lớn trước khi thống kê")
    args = ap.parse_args(argv)
    setup_logging(to_file=False)
    out = build(rebuild=args.rebuild)
    fmt = {"display.width": 220, "display.max_rows": 500, "display.max_columns": 20}
    with pd.option_context(*[x for kv in fmt.items() for x in kv], "display.float_format", "{:.4f}".format):
        log.info("CAR[0,+3], mọi mã ≥ 1 tỷ/phiên:\n%s", summary(out))


if __name__ == "__main__":
    main()
