"""Hạ tầng chia dữ liệu + test chống rò rỉ (ARCHITECTURE §9.1, §13)."""

import numpy as np
import pandas as pd
import pytest
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from ml.common import metrics, research_log
from ml.common.validation import (
    Fold,
    HoldoutAlreadyUsed,
    fold_violations,
    holdout_start,
    label_end,
    open_holdout,
    predict_walk_forward,
    split_holdout,
    walk_forward,
)

H = 5  # kỳ hạn nhãn (phiên)


def _dataset(panel: pd.DataFrame, seed: int = 1) -> pd.DataFrame:
    """Nhãn: lợi suất H phiên tới > 0. Feature: `noise` (ngẫu nhiên), `past` (lợi suất 5 phiên qua — hợp lệ),
    `future` (cố ý cài: lợi suất tương lai + nhiễu)."""
    df = panel.sort_values(["ticker", "date"]).copy()
    g = df.groupby("ticker")["adj_close"]
    df["fwd"] = g.shift(-H) / df["adj_close"] - 1
    df["past"] = df["adj_close"] / g.shift(5) - 1
    rng = np.random.default_rng(seed)
    df["noise"] = rng.normal(size=len(df))
    df["future"] = df["fwd"] + rng.normal(0, 0.03, len(df))
    df["y"] = (df["fwd"] > 0).astype(int)
    df["label_end"] = label_end(df["date"], H)
    return df.dropna(subset=["fwd", "past", "label_end"]).reset_index(drop=True)


@pytest.fixture(scope="module")
def data(panel):
    return _dataset(panel)


def _model():
    return make_pipeline(StandardScaler(), LogisticRegression())


def test_label_end_uses_session_calendar():
    d = pd.Series(pd.to_datetime(["2024-01-05", "2024-01-08", "2024-01-09", "2024-01-10"]))  # T6, T2, T3, T4
    e = label_end(d, 2)
    assert e.iloc[0] == pd.Timestamp("2024-01-09")  # +2 phiên, bỏ qua cuối tuần
    assert e.iloc[1] == pd.Timestamp("2024-01-10")
    assert e.iloc[2:].isna().all()  # chưa đủ phiên → chưa có nhãn
    with pytest.raises(ValueError):
        label_end(d, 1, calendar=d.iloc[1:])  # ngày không có trong lịch
    with pytest.raises(ValueError):
        label_end(d, 0)


def test_split_holdout_locks_last_six_months_and_purges(data):
    research, holdout = split_holdout(data)
    start = holdout_start(data["date"])
    assert start == pd.Timestamp("2023-07-01")
    assert pd.to_datetime(holdout["date"]).min() >= start
    assert (pd.to_datetime(research["date"]) < start).all()
    assert (pd.to_datetime(research["label_end"]) < start).all()  # nhãn không chạm vào holdout
    # mẫu cuối tháng 6 có nhãn rơi vào tháng 7 → bị bỏ khỏi cả hai phần
    assert len(research) + len(holdout) < data["label_end"].notna().sum()


def test_walk_forward_expanding_with_purging_and_embargo(data):
    research, _ = split_holdout(data)
    folds = list(walk_forward(research, min_train_months=24))
    assert folds[0].test_month == pd.Period("2021-01", "M")
    assert folds[-1].test_month == pd.Period("2023-06", "M")
    assert fold_violations(research, folds) == []
    sizes = [len(f.train_idx) for f in folds]
    assert sizes == sorted(sizes)  # cửa sổ mở rộng
    d = pd.to_datetime(research["date"])
    for f in folds[:3]:
        last_train = d.iloc[f.train_idx].max()
        # purging: H phiên trước tập test không được train
        assert len(pd.bdate_range(last_train, f.test_start)) - 1 > H
    emb = list(walk_forward(research, min_train_months=24, embargo=10))
    for a, b in zip(folds, emb, strict=True):
        assert len(b.train_idx) < len(a.train_idx)
        assert d.iloc[b.train_idx].max() < d.iloc[a.train_idx].max()


def test_fold_violations_catches_overlap(data):
    research, _ = split_holdout(data)
    d = pd.to_datetime(research["date"])
    t0 = pd.Timestamp("2022-01-03")
    bad = Fold(
        test_month=pd.Period("2022-01", "M"),
        train_idx=np.flatnonzero(d < t0),  # không purge: nhãn các phiên cuối tháng 12 chồng lấn tháng 1
        test_idx=np.flatnonzero((d >= t0) & (d < "2022-02-01")),
        train_end=d[d < t0].max(),
        test_start=t0,
        test_end=pd.Timestamp("2022-01-31"),
    )
    assert any("purging" in v for v in fold_violations(research, [bad]))
    shuffled = Fold(bad.test_month, np.flatnonzero(d >= t0), bad.test_idx, t0, t0, t0)
    msgs = fold_violations(research, [shuffled])
    assert any("trùng" in v for v in msgs) and any("trước test" in v for v in msgs)


def test_random_feature_gives_auc_near_half(data):
    research, _ = split_holdout(data)
    folds = list(walk_forward(research, min_train_months=24))
    oof = predict_walk_forward(research, ["noise"], "y", _model(), folds)
    per_fold = metrics.auc_by_fold(oof)
    assert len(per_fold) == len(folds)
    a = per_fold.mean()
    assert abs(a - 0.5) < 0.01
    assert metrics.too_good("auc", a) is None


def test_planted_future_feature_is_flagged(data):
    research, _ = split_holdout(data)
    folds = list(walk_forward(research, min_train_months=24))
    oof = predict_walk_forward(research, ["past", "future"], "y", _model(), folds)
    a = metrics.auc_by_fold(oof).mean()
    assert a > 0.8
    assert "rò rỉ" in metrics.too_good("auc", a)


def test_open_holdout_only_once_per_version(data):
    h = open_holdout(data, "fc_1m", "v1")
    assert len(h) and pd.to_datetime(h["date"]).min() >= pd.Timestamp("2023-07-01")
    with pytest.raises(HoldoutAlreadyUsed):
        open_holdout(data, "fc_1m", "v1")
    open_holdout(data, "fc_1m", "v2")
    open_holdout(data, "fc_1m", "v1", force=True)
    log = research_log.runs(kind="holdout", name="fc_1m")
    assert list(log["version"]) == ["v1", "v2", "v1"]
