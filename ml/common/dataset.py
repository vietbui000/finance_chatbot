"""Bảng giá toàn thị trường dạng dọc cho nghiên cứu và model (ARCHITECTURE §9).

Giá nằm ở mỗi mã một file (`processed/prices/{TICKER}.parquet`). Với backend MinIO, đọc 1.700+ file mất vài phút,
nên task `build_panel` (sau giá và giá gốc) gộp sẵn thành một file:

    python -m ml.common.dataset                  # dựng lại processed/panel/prices.parquet (~1 phút)

    panel = load_prices(start="2015-01-01")       # date, ticker, open…close, volume, value, exchange, at_ceiling…
    cal = calendar(panel)                         # lịch phiên = phiên của VN-Index
    panel["fwd_21"] = forward_returns(panel, 21, cal)
    panel["liquid"] = liquid(panel, min_value=5e9)

Quy ước:
- `close`, `open`, `high`, `low` là giá **đã điều chỉnh** (nguồn trả sẵn); `at_ceiling` / `at_floor` lấy từ giá gốc
  dựng lại (`processed/prices_unadjusted`) — trống nếu chưa dựng được.
- Gồm cả mã đã huỷ niêm yết (chống survivorship bias).
- Với backend MinIO, `load_prices` giữ một bản sao ở `DATA_DIR/cache/panel/` và chỉ tải lại khi panel được dựng
  lại (so mã phiên bản trong `processed/panel/prices.json`) — tải 90 MB qua mạng mất hơn 1 phút.
- Mọi phép tính theo **lịch phiên của thị trường**, không theo các dòng của từng mã: mã không giao dịch một phiên
  thì phiên đó vẫn được đếm.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from core import paths
from core.calendar import TZ
from core.config import get_settings
from core.storage import LocalStorage, Storage, get_storage

log = logging.getLogger(__name__)

INDEX = "VNINDEX"
PRICE_COLUMNS = ["date", "open", "high", "low", "close", "volume", "value"]
UNADJ_COLUMNS = ["date", "exchange", "at_ceiling", "at_floor"]
FFILL_LIMIT = 5  # giá cuối cùng của mã được dùng tối đa chừng này phiên khi tính lợi suất tương lai


def _ticker_of(key: str) -> str:
    return key.rsplit("/", 1)[-1].removesuffix(".parquet")


def _read_one(st: Storage, key: str) -> pd.DataFrame | None:
    t = _ticker_of(key)
    df = st.read_parquet(key, columns=PRICE_COLUMNS)
    if df.empty:
        return None
    ukey = paths.price_unadjusted(t)
    if st.exists(ukey):
        u = st.read_parquet(ukey, columns=UNADJ_COLUMNS)
        df = df.merge(u, on="date", how="left")
    else:
        df = df.assign(exchange=None, at_ceiling=pd.NA, at_floor=pd.NA)
    return df.assign(
        ticker=t,
        exchange=df["exchange"].astype("string"),
        at_ceiling=df["at_ceiling"].astype("boolean"),
        at_floor=df["at_floor"].astype("boolean"),
    )


def build_panel(storage: Storage | None = None, workers: int = 16) -> pd.DataFrame:
    """Đọc giá mọi mã (song song), gộp và ghi `processed/panel/prices.parquet`."""
    st = storage or get_storage()
    t0 = time.monotonic()
    keys = sorted(k for k in st.list("processed/prices/") if k.endswith(".parquet"))
    with ThreadPoolExecutor(workers) as pool:
        parts = [p for p in pool.map(lambda k: _read_one(st, k), keys) if p is not None]
    if not parts:
        raise RuntimeError("Không có file giá nào trong processed/prices/")
    df = pd.concat(parts, ignore_index=True)
    df["date"] = pd.to_datetime(df["date"]).dt.tz_localize(None).dt.normalize()
    df["ticker"] = df["ticker"].astype("category")
    df["exchange"] = df["exchange"].astype("category")
    for c in ("at_ceiling", "at_floor"):
        df[c] = df[c].astype("boolean")
    df = df[["date", "ticker", *PRICE_COLUMNS[1:], "exchange", "at_ceiling", "at_floor"]]
    df = df.sort_values(["ticker", "date"], ignore_index=True)
    dup = df.duplicated(["ticker", "date"])
    if dup.any():
        log.warning("Bỏ %d dòng trùng (ticker, date)", int(dup.sum()))
        df = df[~dup].reset_index(drop=True)
    st.write_parquet(paths.PANEL_PRICES, df)
    meta = {
        "version": datetime.now(TZ).isoformat(timespec="seconds"),
        "rows": len(df),
        "tickers": int(df["ticker"].nunique()),
        "first": str(df["date"].min().date()),
        "last": str(df["date"].max().date()),
    }
    st.write_json(paths.PANEL_META, meta)  # ghi sau file panel: có meta mới nghĩa là panel đã ghi xong
    log.info(
        "Panel giá: %d mã, %d dòng, %s → %s (%.0f s)",
        df["ticker"].nunique(),
        len(df),
        df["date"].min().date(),
        df["date"].max().date(),
        time.monotonic() - t0,
    )
    return df


def _cache_dir() -> Path:
    return get_settings().data_dir / "cache" / "panel"


def _local_panel(st: Storage) -> Path | None:
    """Đường dẫn file panel trên máy: chính file đó (backend local) hoặc bản sao đã khớp phiên bản (MinIO)."""
    if isinstance(st, LocalStorage):
        return None
    if not st.exists(paths.PANEL_META):
        return None
    version = st.read_json(paths.PANEL_META).get("version")
    d = _cache_dir()
    data, meta = d / "prices.parquet", d / "prices.json"
    if data.is_file() and meta.is_file() and json.loads(meta.read_text("utf-8")).get("version") == version:
        return data
    t0 = time.monotonic()
    d.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(st.read_bytes(paths.PANEL_PRICES))
        os.replace(tmp, data)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    meta.write_text(json.dumps({"version": version}), "utf-8")
    log.info("Tải panel giá về bản sao trên máy (phiên bản %s, %.0f s)", version, time.monotonic() - t0)
    return data


def load_prices(
    start=None, end=None, tickers: list[str] | None = None, columns: list[str] | None = None, storage=None
) -> pd.DataFrame:
    """Đọc panel đã dựng, lọc theo ngày / mã / cột."""
    st = storage or get_storage()
    if not st.exists(paths.PANEL_PRICES):
        raise FileNotFoundError("Chưa có panel giá — chạy `python -m ml.common.dataset`")
    filters = []
    if start is not None:
        filters.append(("date", ">=", pd.Timestamp(start)))
    if end is not None:
        filters.append(("date", "<=", pd.Timestamp(end)))
    if tickers:
        filters.append(("ticker", "in", list(tickers)))
    cols = None if columns is None else list(dict.fromkeys(["date", "ticker", *columns]))
    local = _local_panel(st)
    kw = {"columns": cols, "filters": filters or None}
    df = pd.read_parquet(local, **kw) if local else st.read_parquet(paths.PANEL_PRICES, **kw)
    if isinstance(df["ticker"].dtype, pd.CategoricalDtype):
        df["ticker"] = df["ticker"].cat.remove_unused_categories()
    return df.reset_index(drop=True)


def calendar(panel: pd.DataFrame | None = None, storage=None) -> pd.DatetimeIndex:
    """Lịch phiên: phiên của VN-Index; không có chỉ số thì dùng mọi ngày có trong `panel`."""
    st = storage or get_storage()
    key = paths.index_processed(INDEX)
    if st.exists(key):
        d = pd.to_datetime(st.read_parquet(key, columns=["date"])["date"]).dt.tz_localize(None).dt.normalize()
        cal = pd.DatetimeIndex(d.unique()).sort_values()
        if panel is not None and len(panel):
            lo, hi = panel["date"].min(), panel["date"].max()
            cal = cal[(cal >= lo) & (cal <= hi)]
        return cal
    if panel is None:
        raise FileNotFoundError("Không có VN-Index để làm lịch phiên")
    return pd.DatetimeIndex(pd.to_datetime(panel["date"]).unique()).sort_values()


def wide(panel: pd.DataFrame, col: str, cal: pd.DatetimeIndex) -> pd.DataFrame:
    """Bảng rộng phiên × mã theo lịch `cal`; phiên mã không giao dịch → NaN."""
    p = panel[["date", "ticker", col]].assign(ticker=panel["ticker"].astype(str))
    w = p.pivot(index="date", columns="ticker", values=col)
    return w.reindex(cal).astype(float)


def _long(w: pd.DataFrame, panel: pd.DataFrame) -> pd.Series:
    """Đưa bảng rộng (date × ticker) về đúng thứ tự dòng của `panel`; ngày ngoài lịch → NaN."""
    r = w.index.get_indexer(pd.to_datetime(panel["date"]))
    c = w.columns.get_indexer(panel["ticker"].astype(str))
    vals = w.to_numpy()[np.maximum(r, 0), np.maximum(c, 0)]
    return pd.Series(np.where((r >= 0) & (c >= 0), vals, np.nan), index=panel.index)


def forward_returns(panel: pd.DataFrame, horizon: int, cal: pd.DatetimeIndex | None = None) -> pd.Series:
    """Lợi suất từ đóng cửa phiên t tới đóng cửa phiên t + `horizon` **theo lịch thị trường**.
    Phiên đích mã không giao dịch → dùng giá gần nhất trong kỳ hạn: mã ngừng giao dịch / huỷ niêm yết giữa kỳ coi như
    bán ở giá cuối. Không bỏ các mẫu này — bỏ đi là chọn lọc theo kết cục (mã sắp huỷ thường đang giảm mạnh)."""
    cal = calendar(panel) if cal is None else cal
    close = wide(panel, "close", cal)
    fwd = close.ffill(limit=max(FFILL_LIMIT, horizon)).shift(-horizon) / close - 1
    return _long(fwd, panel).rename(f"fwd_{horizon}")


def past_returns(panel: pd.DataFrame, n: int, skip: int = 0, cal: pd.DatetimeIndex | None = None) -> pd.Series:
    """Lợi suất từ phiên t − n tới t − `skip` theo lịch thị trường (vd. momentum 12-1: n=252, skip=21)."""
    cal = calendar(panel) if cal is None else cal
    close = wide(panel, "close", cal).ffill(limit=FFILL_LIMIT)
    past = close.shift(skip) / close.shift(n) - 1
    return _long(past, panel).rename(f"ret_{n}_{skip}")


def liquid(
    panel: pd.DataFrame, min_value: float = 5e9, window: int = 20, cal: pd.DatetimeIndex | None = None
) -> pd.Series:
    """GTGD trung bình `window` phiên lịch tới phiên t (phiên không giao dịch tính là 0) ≥ `min_value` đồng.
    Universe dự báo (AR §9.4): > 5 tỷ/phiên. Chưa lọc mã bị cảnh báo/kiểm soát (chưa có dữ liệu)."""
    cal = calendar(panel) if cal is None else cal
    val = wide(panel, "value", cal).fillna(0.0)
    avg = val.rolling(window, min_periods=window).mean()
    return pd.Series(_long(avg, panel).to_numpy() >= min_value, index=panel.index, name="liquid")


def tradable(panel: pd.DataFrame) -> pd.DataFrame:
    """Cột `can_buy` / `can_sell` cho `ml.common.backtest.simulate`: đóng cửa ở giá trần → coi như không mua được
    (trắng bên bán), ở giá sàn → không bán được. Chưa có dữ liệu trần/sàn → coi là giao dịch được."""
    out = pd.DataFrame(index=panel.index)
    out["can_buy"] = ~panel["at_ceiling"].astype("boolean").fillna(False).to_numpy(dtype=bool)
    out["can_sell"] = ~panel["at_floor"].astype("boolean").fillna(False).to_numpy(dtype=bool)
    return out


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--workers", type=int, default=16)
    args = ap.parse_args(argv)
    setup_logging(to_file=False)
    build_panel(workers=args.workers)


if __name__ == "__main__":
    main()
