"""Chia dữ liệu cho mọi model và nghiên cứu (ARCHITECTURE §9.1) — chống rò rỉ tương lai.

Dữ liệu là bảng dọc, mỗi dòng một mẫu (ticker, date), có:
- `date`: phiên ra dự báo (feature chỉ dùng dữ liệu biết được tới cuối phiên này);
- `label_end`: phiên mà nhãn được biết hết (date + kỳ hạn phiên), tính bằng `label_end()`.

    df["label_end"] = label_end(df["date"], horizon=21)
    research, holdout = split_holdout(df)              # 6 tháng cuối khoá lại
    for fold in walk_forward(research, min_train_months=24):
        train, test = research.iloc[fold.train_idx], research.iloc[fold.test_idx]

Quy tắc:
- Walk-forward mở rộng theo tháng: train mọi tháng trước → test tháng kế tiếp; không xáo trộn.
- Purging: mẫu train phải có `label_end` **trước** phiên đầu của tập test (nhãn không chồng lấn).
- Embargo: bỏ thêm `embargo` phiên giáp ranh trước tập test (phòng feature có độ trễ chưa tính hết).
- Holdout: 6 tháng lịch cuối; mẫu nghiên cứu có nhãn chạm vào holdout bị bỏ. Chỉ mở bằng
  `open_holdout()` — mỗi (model, phiên bản) một lần, có ghi nhật ký.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np
import pandas as pd

HOLDOUT_MONTHS = 6


class HoldoutAlreadyUsed(RuntimeError):
    pass


def sessions(dates) -> pd.DatetimeIndex:
    """Lịch phiên = các ngày có trong dữ liệu, đã sắp xếp, không trùng."""
    return pd.DatetimeIndex(pd.to_datetime(pd.Series(dates)).dt.normalize().unique()).sort_values()


def label_end(dates: pd.Series, horizon: int, calendar=None) -> pd.Series:
    """Phiên mà nhãn kỳ hạn `horizon` phiên được biết hết (date + horizon phiên theo lịch).
    Mẫu gần cuối lịch chưa đủ phiên → NaT (chưa có nhãn)."""
    if horizon < 1:
        raise ValueError("horizon phải ≥ 1 phiên")
    cal = sessions(dates) if calendar is None else pd.DatetimeIndex(pd.to_datetime(calendar)).sort_values()
    d = pd.to_datetime(dates).dt.normalize()
    pos = cal.searchsorted(d.to_numpy())
    if (pos >= len(cal)).any() or (cal.to_numpy()[np.minimum(pos, len(cal) - 1)] != d.to_numpy()).any():
        raise ValueError("Có ngày không nằm trong lịch phiên")
    end = pos + horizon
    vals = np.where(end < len(cal), cal.to_numpy()[np.minimum(end, len(cal) - 1)], np.datetime64("NaT"))
    return pd.Series(pd.to_datetime(vals), index=dates.index, name="label_end")


def holdout_start(dates, months: int = HOLDOUT_MONTHS) -> pd.Timestamp:
    """Ngày đầu của holdout: đầu tháng lịch thứ `months` tính ngược từ tháng của ngày cuối (gồm tháng cuối)."""
    last = pd.to_datetime(pd.Series(dates)).max()
    return (last.to_period("M") - (months - 1)).start_time


def split_holdout(
    df: pd.DataFrame, months: int = HOLDOUT_MONTHS, date_col: str = "date", end_col: str = "label_end"
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(phần nghiên cứu, holdout). Phần nghiên cứu chỉ giữ mẫu có nhãn biết hết **trước** holdout."""
    d = pd.to_datetime(df[date_col])
    start = holdout_start(d, months)
    e = pd.to_datetime(df[end_col])
    research = df[(d < start) & e.notna() & (e < start)]
    holdout = df[(d >= start) & e.notna()]
    return research, holdout


def open_holdout(
    df: pd.DataFrame, model: str, version: str, *, months: int = HOLDOUT_MONTHS, force: bool = False, **kw
) -> pd.DataFrame:
    """Mở holdout cho một phiên bản lớn của model — mỗi (model, version) một lần; lần mở được ghi nhật ký.
    Mở lại cần `force=True` (cũng được ghi, để biết kết quả holdout đã bị "nhìn" nhiều lần)."""
    from ml.common import research_log

    used = research_log.runs(kind="holdout", name=model)
    if not force and len(used) and (used["version"] == version).any():
        raise HoldoutAlreadyUsed(f"Holdout của {model} {version} đã mở rồi — tạo phiên bản mới hoặc force=True")
    _, holdout = split_holdout(df, months, **kw)
    research_log.log_run(
        "holdout",
        model,
        version=version,
        params={"months": months, "rows": len(holdout), "force": force},
    )
    return holdout


@dataclass(frozen=True)
class Fold:
    test_month: pd.Period
    train_idx: np.ndarray  # vị trí dòng (dùng với .iloc)
    test_idx: np.ndarray
    train_end: pd.Timestamp  # ngày mẫu train cuối cùng
    test_start: pd.Timestamp
    test_end: pd.Timestamp


def walk_forward(
    df: pd.DataFrame,
    *,
    min_train_months: int = 24,
    test_months: int = 1,
    embargo: int = 0,
    date_col: str = "date",
    end_col: str = "label_end",
) -> Iterator[Fold]:
    """Walk-forward mở rộng theo tháng lịch, có purging theo `label_end` và embargo `embargo` phiên."""
    d = pd.to_datetime(df[date_col]).dt.normalize().to_numpy()
    e = pd.to_datetime(df[end_col]).to_numpy()
    labelled = ~np.isnat(e)
    if not labelled.any():
        return
    cal = sessions(d[labelled]).to_numpy()
    months = pd.PeriodIndex(pd.DatetimeIndex(d), freq="M")
    first, last = months[labelled].min(), months[labelled].max()
    m = first + min_train_months
    while m <= last:
        t0, t1 = m.start_time.to_datetime64(), (m + test_months - 1).end_time.to_datetime64()
        test = labelled & (d >= t0) & (d <= t1)
        if test.any():
            first_test = d[test].min()
            cut = cal[max(0, int(np.searchsorted(cal, first_test)) - embargo)]
            train = labelled & (d < cut) & (e < first_test)
            if train.any():
                yield Fold(
                    test_month=m,
                    train_idx=np.flatnonzero(train),
                    test_idx=np.flatnonzero(test),
                    train_end=pd.Timestamp(d[train].max()),
                    test_start=pd.Timestamp(first_test),
                    test_end=pd.Timestamp(d[test].max()),
                )
        m += test_months


def fold_violations(df: pd.DataFrame, folds, date_col: str = "date", end_col: str = "label_end") -> list[str]:
    """Kiểm tra bất biến của các fold — rỗng nghĩa là ổn. Dùng trong test và trước mỗi lần huấn luyện."""
    d = pd.to_datetime(df[date_col]).to_numpy()
    e = pd.to_datetime(df[end_col]).to_numpy()
    out = []
    for f in folds:
        if not len(f.train_idx) or not len(f.test_idx):
            out.append(f"{f.test_month}: fold rỗng")
            continue
        if np.intersect1d(f.train_idx, f.test_idx).size:
            out.append(f"{f.test_month}: train và test trùng mẫu")
        first_test = d[f.test_idx].min()
        if d[f.train_idx].max() >= first_test:
            out.append(f"{f.test_month}: có mẫu train không nằm trước test")
        if (e[f.train_idx] >= first_test).any():
            out.append(f"{f.test_month}: nhãn train chồng lấn tập test (thiếu purging)")
    return out


def predict_walk_forward(df: pd.DataFrame, features: list[str], label: str, model, folds) -> pd.DataFrame:
    """Dự báo ngoài mẫu: mỗi fold `clone(model)` rồi fit **chỉ** trên train (scaler, chọn feature… nằm trong
    pipeline nên cũng chỉ fit trên train). Trả về bảng theo index gốc của `df`: `fold`, `y`, và `p_{lớp}`
    (nếu model có predict_proba) hoặc `pred`."""
    from sklearn.base import clone

    parts = []
    for f in folds:
        tr, te = df.iloc[f.train_idx], df.iloc[f.test_idx]
        if tr[label].nunique() < 2:
            continue
        mdl = clone(model).fit(tr[features], tr[label])
        out = pd.DataFrame({"fold": str(f.test_month), "y": te[label]}, index=te.index)
        if hasattr(mdl, "predict_proba"):
            p = mdl.predict_proba(te[features])
            for j, c in enumerate(mdl.classes_):
                out[f"p_{c}"] = p[:, j]
        else:
            out["pred"] = mdl.predict(te[features])
        parts.append(out)
    return pd.concat(parts) if parts else pd.DataFrame(columns=["fold", "y"])
