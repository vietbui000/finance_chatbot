"""Chỉ số đánh giá (ARCHITECTURE §9.1). Danh mục mô phỏng sau phí nằm ở `ml/common/backtest.py`.

Xác suất: `log_loss`, `brier`, `auc`, `confident_accuracy`, `calibration_table`.
Xếp hạng: `ic_series` (IC Spearman theo ngày) + `ic_summary`, `quantile_returns` / `spread_series`.
Khoảng giá: `interval_coverage` (mục tiêu 75–85% cho khoảng 80%).
Ổn định: `per_period` tính một chỉ số theo từng tháng/năm (cổng phát hành cần ≥ 70% số tháng tốt hơn baseline).
`too_good` cảnh báo kết quả cao bất thường — gần như chắc chắn là rò rỉ.
"""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np
import pandas as pd

# Ngưỡng "đẹp tới mức đáng ngờ" (AR §9.1: kỳ vọng thực tế AUC 1 phiên 0,53–0,57, IC 1 tháng 0,03–0,08)
SUSPICIOUS = {"auc": 0.62, "ic": 0.15}


def _arr(x) -> np.ndarray:
    return np.asarray(x, dtype=float)


def log_loss(y, p, eps: float = 1e-15) -> float:
    """Nhị phân: `p` = xác suất lớp 1. Đa lớp: `p` là ma trận (n, k), `y` là chỉ số lớp 0..k-1."""
    y = np.asarray(y)
    p = np.clip(_arr(p), eps, 1 - eps)
    if p.ndim == 1:
        y = y.astype(float)
        return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))
    p = p / p.sum(axis=1, keepdims=True)
    return float(-np.mean(np.log(p[np.arange(len(y)), y.astype(int)])))


def brier(y, p) -> float:
    """Nhị phân hoặc đa lớp (tổng bình phương sai số trên các lớp, trung bình theo mẫu)."""
    y = np.asarray(y)
    p = _arr(p)
    if p.ndim == 1:
        return float(np.mean((p - y.astype(float)) ** 2))
    onehot = np.zeros_like(p)
    onehot[np.arange(len(y)), y.astype(int)] = 1
    return float(np.mean(((p - onehot) ** 2).sum(axis=1)))


def auc(y, score) -> float:
    """ROC-AUC nhị phân; NaN nếu chỉ có một lớp."""
    from sklearn.metrics import roc_auc_score

    y = np.asarray(y)
    return float(roc_auc_score(y, _arr(score))) if len(np.unique(y)) == 2 else float("nan")


def auc_by_fold(oof: pd.DataFrame, prob: str = "p_1", y: str = "y", fold: str = "fold") -> pd.Series:
    """AUC từng fold của bảng dự báo ngoài mẫu (`predict_walk_forward`). Dùng trung bình của chuỗi này,
    **không** dùng AUC gộp mọi fold: hệ số chặn đổi theo tỉ lệ tăng nền của từng giai đoạn làm AUC gộp lệch
    (feature ngẫu nhiên cho AUC gộp ~0,48 dù từng fold ~0,50)."""
    return oof.groupby(fold).apply(lambda g: auc(g[y], g[prob]), include_groups=False).rename("auc")


def confident_accuracy(y, p, threshold: float = 0.6) -> tuple[float, float]:
    """(độ chính xác, tỉ lệ phủ) trên các mẫu mà xác suất lớp cao nhất ≥ `threshold`."""
    y = np.asarray(y)
    p = _arr(p)
    if p.ndim == 1:
        p = np.column_stack([1 - p, p])
    top = p.max(axis=1)
    mask = top >= threshold
    if not mask.any():
        return float("nan"), 0.0
    return float(np.mean(p[mask].argmax(axis=1) == y[mask].astype(int))), float(mask.mean())


def calibration_table(y, p, bins: int = 10) -> pd.DataFrame:
    """Xác suất dự báo trung bình so với tần suất thực theo nhóm — nhóm dự báo 60% nên đúng 55–65%."""
    p = _arr(p)
    edges = np.linspace(0, 1, bins + 1)
    b = np.clip(np.digitize(p, edges[1:-1]), 0, bins - 1)
    df = pd.DataFrame({"bin": b, "p": p, "y": np.asarray(y, dtype=float)})
    g = df.groupby("bin").agg(predicted=("p", "mean"), actual=("y", "mean"), n=("y", "size"))
    g.index = [f"{edges[i]:.1f}–{edges[i + 1]:.1f}" for i in g.index]
    return g


def interval_coverage(y, lo, hi) -> float:
    """Tỉ lệ giá trị thực nằm trong [lo, hi]."""
    y, lo, hi = _arr(y), _arr(lo), _arr(hi)
    return float(np.mean((y >= lo) & (y <= hi)))


# ---------- xếp hạng ----------
def ic_series(df: pd.DataFrame, score: str, ret: str, by: str = "date", min_names: int = 10) -> pd.Series:
    """IC Spearman giữa điểm và lợi suất tương lai, mỗi ngày một giá trị (bỏ ngày có < `min_names` mã)."""
    d = df[[by, score, ret]].dropna()
    d = d[d.groupby(by)[score].transform("size") >= min_names]
    if d.empty:
        return pd.Series(dtype=float, name="ic")
    r = d.groupby(by)[[score, ret]].rank()
    r[by] = d[by]
    out = r.groupby(by).apply(lambda g: g[score].corr(g[ret]), include_groups=False)
    return out.dropna().rename("ic")


def ic_summary(ic: pd.Series) -> dict:
    """Trung bình, độ lệch chuẩn, t-stat (chưa hiệu chỉnh tự tương quan), tỉ lệ kỳ dương, số kỳ."""
    ic = ic.dropna()
    n = len(ic)
    if n == 0:
        return {"mean": float("nan"), "std": float("nan"), "t": float("nan"), "positive": float("nan"), "n": 0}
    sd = float(ic.std()) if n > 1 else float("nan")
    t = float(ic.mean() / sd * math.sqrt(n)) if n > 1 and sd > 0 else float("nan")
    return {"mean": float(ic.mean()), "std": sd, "t": t, "positive": float((ic > 0).mean()), "n": n}


def quantile_returns(
    df: pd.DataFrame, score: str, ret: str, n: int = 5, by: str = "date", min_names: int = 10
) -> pd.DataFrame:
    """Lợi suất trung bình từng nhóm (1 = điểm thấp nhất … n = cao nhất), mỗi ngày một dòng."""
    d = df[[by, score, ret]].dropna()
    d = d[d.groupby(by)[score].transform("size") >= max(min_names, n)]
    if d.empty:
        return pd.DataFrame(columns=range(1, n + 1))
    pct = d.groupby(by)[score].rank(method="first", pct=True)
    d = d.assign(q=np.ceil(pct * n).clip(1, n).astype(int))
    return d.groupby([by, "q"])[ret].mean().unstack("q")


def spread_series(df: pd.DataFrame, score: str, ret: str, n: int = 5, **kw) -> pd.Series:
    """Chênh lệch lợi suất nhóm cao nhất − thấp nhất theo ngày."""
    q = quantile_returns(df, score, ret, n=n, **kw)
    return (q[n] - q[1]).rename("spread") if len(q) else pd.Series(dtype=float, name="spread")


# ---------- ổn định theo thời gian ----------
def per_period(
    df: pd.DataFrame, fn: Callable[[pd.DataFrame], float], date_col: str = "date", freq: str = "M"
) -> pd.Series:
    """Áp `fn` lên từng kỳ (tháng `M`, năm `Y`…) của `df` → chuỗi theo kỳ."""
    per = pd.to_datetime(df[date_col]).dt.to_period(freq)
    return df.groupby(per).apply(fn, include_groups=False).rename("value")


def beats_share(model: pd.Series, baseline: pd.Series, higher_is_better: bool = True) -> float:
    """Tỉ lệ kỳ model tốt hơn baseline (cổng phát hành: ≥ 70%)."""
    m, b = model.align(baseline, join="inner")
    ok = m.notna() & b.notna()
    if not ok.any():
        return float("nan")
    diff = (m - b)[ok] if higher_is_better else (b - m)[ok]
    return float((diff > 0).mean())


def too_good(metric: str, value: float) -> str | None:
    """Câu cảnh báo nếu chỉ số cao bất thường (AUC/IC) — kiểm tra rò rỉ trước khi vui mừng."""
    limit = SUSPICIOUS.get(metric)
    if limit is None or value is None or math.isnan(value):
        return None
    if metric == "auc":
        value = max(value, 1 - value)  # AUC thấp bất thường cũng là tín hiệu (đảo dấu)
    else:
        value = abs(value)
    if value > limit:
        return f"{metric.upper()} = {value:.3f} vượt ngưỡng đáng ngờ {limit} — gần như chắc chắn có rò rỉ dữ liệu"
    return None
