"""Kiểm tra rò rỉ tương lai trong code tạo feature (ARCHITECTURE §9.1, §13).

Nguyên tắc: feature của ngày D **không được đổi** khi thêm dữ liệu sau D. Cắt dữ liệu gốc tại vài mốc,
tính lại feature, so với bản tính trên toàn bộ dữ liệu — lệch là feature đang nhìn trước.

    bad = point_in_time_violations(build_features, raw_prices, cutoffs=["2021-06-30", "2023-03-31"])
    assert bad.empty, bad

`build(raw) -> DataFrame` phải trả về các cột khoá (mặc định `ticker`, `date`) cùng các cột feature.
Bắt được: `shift(-k)`, cửa sổ căn giữa, chuẩn hoá bằng thống kê toàn kỳ, điền ngược (`bfill`)…
Không bắt được: rò rỉ nằm sẵn trong dữ liệu gốc (vd. dùng `published_at` thay vì `received_at`) — phần đó
phải kiểm tra ở pipeline.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

import numpy as np
import pandas as pd


def point_in_time_violations(
    build: Callable[[pd.DataFrame], pd.DataFrame],
    raw: pd.DataFrame,
    cutoffs: Iterable,
    *,
    date_col: str = "date",
    keys: tuple[str, ...] = ("ticker", "date"),
    rtol: float = 1e-9,
    atol: float = 1e-12,
) -> pd.DataFrame:
    """Bảng vi phạm (cutoff, feature, số dòng lệch, ví dụ) — rỗng nghĩa là không thấy rò rỉ."""
    raw_dates = pd.to_datetime(raw[date_col])
    full = build(raw)
    full = full.assign(**{date_col: pd.to_datetime(full[date_col])})
    feats = [c for c in full.columns if c not in keys]
    out = []
    for c in cutoffs:
        c = pd.Timestamp(c)
        part = build(raw[raw_dates <= c])
        part = part.assign(**{date_col: pd.to_datetime(part[date_col])})
        a = full[full[date_col] <= c].set_index(list(keys)).sort_index()
        b = part[part[date_col] <= c].set_index(list(keys)).sort_index()
        missing = a.index.symmetric_difference(b.index)
        if len(missing):
            out.append((c, "<dòng>", len(missing), str(missing[0])))
        common = a.index.intersection(b.index)
        for f in feats:
            x, y = a.loc[common, f], b.loc[common, f]
            if pd.api.types.is_numeric_dtype(x) and pd.api.types.is_numeric_dtype(y):
                xv, yv = x.to_numpy(dtype=float), y.to_numpy(dtype=float)
                same = np.isclose(xv, yv, rtol=rtol, atol=atol) | (np.isnan(xv) & np.isnan(yv))
            else:
                same = ((x == y) | (x.isna() & y.isna())).to_numpy()
            if not same.all():
                out.append((c, f, int((~same).sum()), str(common[np.flatnonzero(~same)[0]])))
    return pd.DataFrame(out, columns=["cutoff", "feature", "rows", "example"])


def default_cutoffs(dates, n: int = 4) -> list[pd.Timestamp]:
    """`n` mốc cắt rải đều trong khoảng dữ liệu (bỏ hai đầu)."""
    d = pd.DatetimeIndex(pd.to_datetime(pd.Series(dates)).unique()).sort_values()
    if len(d) < n + 2:
        return list(d[1:-1])
    return [d[int(i)] for i in np.linspace(0, len(d) - 1, n + 2)[1:-1]]
