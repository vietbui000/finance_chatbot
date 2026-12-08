"""Event study — đo phản ứng giá thực tế quanh một tin (ARCHITECTURE §9.7, bước 1).

    β          = hồi quy lợi suất mã theo VN-Index trên EST_LEN phiên, kết thúc EST_GAP phiên trước ngày 0
    AR(t)      = r_mã(t) − β · r_VNINDEX(t)
    CAR[a,b]   = Σ AR(t), t từ a đến b
    CAR_z      = CAR / (σ_AR × √số phiên)          σ_AR: độ lệch chuẩn AR trong cửa sổ ước lượng
    abn_value  = GTGD ngày 0 / TB GTGD 20 phiên trước (value_20)

- **Ngày 0** = phiên đầu tiên thị trường phản ứng được: tin trước 14:45 của một phiên → chính phiên đó; từ 14:45, cuối
  tuần, ngày nghỉ → phiên kế tiếp. Lịch phiên lấy từ VN-Index (ngày nghỉ thật), không từ config/holidays.yaml.
- Thời điểm dùng: `published_at`. Tin cũ nhập lại có `received_at` là ngày nhập nên không dùng được; với tin thời
  gian thực, truyền `received_at` nếu nhận trễ (ARCHITECTURE §9.1).
- Giá đã điều chỉnh; phiên mã không giao dịch → lợi suất 0 (giá giữ nguyên). Cửa sổ vượt quá phiên giao dịch cuối
  của mã (huỷ niêm yết, dữ liệu chưa tới) → CAR trống. Cần ≥ MIN_EST phiên có giao dịch để ước lượng β.
- `truncated`: chạm trần/sàn trong [0, +3] → phản ứng bị biên độ chặn, CAR đánh giá thấp mức tác động.
- `n_same_day`: số tin của cùng mã có cùng ngày 0 — tác động không tách riêng được cho từng tin.
- `car_m5_m1` lớn → giá chạy trước tin (rò rỉ thông tin, hoặc tin là kết quả của biến động giá).

Tính hàng loạt bằng tổng tích luỹ (không lặp từng tin): ~100 nghìn tin trong vài giây.

    python -m ml.event.event_study       # mọi tin doanh nghiệp đã phân loại → features/events/news_car.parquet
"""

from __future__ import annotations

import argparse
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np
import pandas as pd

from core import paths
from core.calendar import MARKET_CLOSE, TZ
from core.storage import Storage, get_storage

log = logging.getLogger(__name__)

EST_LEN = 120  # số phiên ước lượng β
EST_GAP = 10  # bỏ chừng này phiên sát ngày 0 (tránh lẫn phản ứng sớm vào β)
MIN_EST = 60  # cần ≥ chừng này phiên có giao dịch trong cửa sổ ước lượng
VALUE_LOOKBACK = 20
MIN_SIGMA = 1e-8  # σ nhỏ hơn (sai số làm tròn của tổng tích luỹ) → coi như 0, không chuẩn hoá
TRUNCATE_WINDOW = (0, 3)
WINDOWS: tuple[tuple[int, int], ...] = ((-5, -1), (0, 0), (0, 1), (0, 3), (0, 5), (0, 20))


def window_name(a: int, b: int) -> str:
    """(−5, −1) → "m5_m1", (0, 3) → "0_3"."""
    return "_".join(f"m{-x}" if x < 0 else str(x) for x in (a, b))


def day_zero(published_at: pd.Series, cal: pd.DatetimeIndex) -> pd.Series:
    """Ngày 0 cho từng tin theo lịch phiên `cal` (NaT nếu sau phiên cuối của lịch)."""
    ts = pd.to_datetime(published_at)
    ts = ts.dt.tz_convert(TZ) if ts.dt.tz is not None else ts.dt.tz_localize(TZ)
    local = ts.dt.tz_localize(None)
    day = local.dt.normalize()
    close = pd.Timedelta(hours=MARKET_CLOSE.hour, minutes=MARKET_CLOSE.minute)
    first = day + pd.to_timedelta((local - day >= close).astype(int), unit="D")  # sau 14:45 → từ ngày hôm sau
    pos = cal.searchsorted(first.to_numpy())
    out = pd.Series(pd.NaT, index=published_at.index, dtype="datetime64[ns]")
    ok = pos < len(cal)
    out[ok] = cal[pos[ok]]
    return out


@dataclass
class Market:
    """Bảng rộng phiên × mã theo lịch VN-Index."""

    cal: pd.DatetimeIndex
    close: pd.DataFrame  # giá đã điều chỉnh, NaN ở phiên không giao dịch
    index_close: pd.Series
    value: pd.DataFrame | None = None  # GTGD
    limit: pd.DataFrame | None = None  # True nếu đóng cửa ở trần hoặc sàn

    @classmethod
    def from_panel(cls, panel: pd.DataFrame, index_close: pd.Series, cal: pd.DatetimeIndex | None = None) -> Market:
        from ml.common import dataset as ds

        cal = ds.calendar(panel) if cal is None else cal
        value = ds.wide(panel, "value", cal) if "value" in panel else None
        limit = None
        if "at_ceiling" in panel and "at_floor" in panel:
            p = panel.assign(
                _limit=panel["at_ceiling"].astype("boolean").fillna(False)
                | panel["at_floor"].astype("boolean").fillna(False)
            )
            limit = ds.wide(p.assign(_limit=p["_limit"].astype(float)), "_limit", cal).fillna(0.0) > 0
        return cls(cal, ds.wide(panel, "close", cal), index_close.reindex(cal).ffill(), value, limit)

    @classmethod
    def load(cls, start=None, tickers: list[str] | None = None) -> Market:
        from ml.common import dataset as ds

        cols = ["close", "value", "at_ceiling", "at_floor"]
        panel = ds.load_prices(start=start, tickers=tickers, columns=cols)
        idx = get_storage().read_parquet(paths.index_processed(ds.INDEX), columns=["date", "close"])
        s = pd.Series(idx["close"].to_numpy(float), index=pd.to_datetime(idx["date"]).dt.tz_localize(None))
        return cls.from_panel(panel, s.sort_index(), ds.calendar(panel))


def _cum(a: np.ndarray) -> np.ndarray:
    """Tổng tích luỹ có hàng 0 ở đầu: S[k] = Σ a[:k] → tổng a[i:j] = S[j] − S[i]."""
    return np.concatenate([np.zeros((1, *a.shape[1:])), np.cumsum(a, axis=0)])


def study(events: pd.DataFrame, mkt: Market, windows: tuple[tuple[int, int], ...] = WINDOWS) -> pd.DataFrame:
    """`events`: cột `ticker`, `published_at` (+ cột khác giữ nguyên). Trả về thêm: day0, beta, sigma, est_n,
    car_<cửa sổ>, z_<cửa sổ>, abn_value, truncated, n_same_day. Mã không có giá / thiếu dữ liệu → giá trị trống."""
    ev = events.copy()
    ev["day0"] = day_zero(ev["published_at"], mkt.cal)
    tickers = mkt.close.columns
    T = len(mkt.cal)
    j = tickers.get_indexer(ev["ticker"].astype(str))
    i0 = mkt.cal.get_indexer(ev["day0"])
    ok = (j >= 0) & (i0 >= 0)

    close = mkt.close.to_numpy(float)
    traded = ~np.isnan(close)
    px = mkt.close.ffill().to_numpy(float)
    r = np.nan_to_num(px[1:] / px[:-1] - 1)  # lợi suất phiên t (t ≥ 1); trước niêm yết / không giao dịch → 0
    r = np.vstack([np.zeros((1, close.shape[1])), r])
    m = np.nan_to_num(mkt.index_close.pct_change().to_numpy(float))
    last_trade = np.where(traded.any(axis=0), T - 1 - np.argmax(traded[::-1], axis=0), -1)

    S_r, S_n = _cum(r), _cum(traded.astype(float))
    S_m, S_mm = _cum(m), _cum(m * m)
    S_rm, S_rr = _cum(r * m[:, None]), _cum(r * r)

    jj, ii = np.where(ok, j, 0), np.where(ok, i0, 0)
    lo, hi = np.clip(ii - EST_GAP - EST_LEN, 0, T), np.clip(ii - EST_GAP, 0, T)
    n = (hi - lo).astype(float)
    n_tr = S_n[hi, jj] - S_n[lo, jj]
    sr, sm = S_r[hi, jj] - S_r[lo, jj], S_m[hi] - S_m[lo]
    smm, srm, srr = S_mm[hi] - S_mm[lo], S_rm[hi, jj] - S_rm[lo, jj], S_rr[hi, jj] - S_rr[lo, jj]
    with np.errstate(divide="ignore", invalid="ignore"):
        beta = (srm - sr * sm / n) / (smm - sm * sm / n)
        sse = srr - 2 * beta * srm + beta**2 * smm  # Σ AR²
        s_ar = sr - beta * sm  # Σ AR
        sigma = np.sqrt(np.maximum(sse - s_ar**2 / n, 0) / (n - 1))
    est_ok = ok & (n_tr >= MIN_EST) & np.isfinite(beta)
    ev["beta"] = np.where(est_ok, beta, np.nan)
    ev["sigma"] = np.where(est_ok, sigma, np.nan)
    ev["est_n"] = np.where(ok, n_tr, np.nan)

    for a, b in windows:
        s, e = ii + a, ii + b + 1  # các phiên [i0+a, i0+b]
        valid = est_ok & (s >= 0) & (e <= T) & (last_trade[jj] >= ii + b)
        s, e = np.clip(s, 0, T), np.clip(e, 0, T)
        car = (S_r[e, jj] - S_r[s, jj]) - beta * (S_m[e] - S_m[s])
        name = window_name(a, b)
        ev[f"car_{name}"] = np.where(valid, car, np.nan)
        with np.errstate(divide="ignore", invalid="ignore"):
            z = car / (sigma * np.sqrt(b - a + 1))
        ev[f"z_{name}"] = np.where(valid & (sigma > MIN_SIGMA), z, np.nan)

    if mkt.value is not None:
        v = mkt.value.fillna(0.0).to_numpy(float)
        S_v = _cum(v)
        prev = (S_v[ii, jj] - S_v[np.clip(ii - VALUE_LOOKBACK, 0, T), jj]) / VALUE_LOOKBACK
        with np.errstate(divide="ignore", invalid="ignore"):
            ev["abn_value"] = np.where(ok & (ii >= VALUE_LOOKBACK) & (prev > 0), v[ii, jj] / prev, np.nan)
        ev["value_20"] = np.where(ok & (ii >= VALUE_LOOKBACK), prev, np.nan)  # GTGD TB 20 phiên trước ngày 0
    if mkt.limit is not None:
        S_l = _cum(mkt.limit.to_numpy(float))
        a, b = TRUNCATE_WINDOW
        hits = S_l[np.clip(ii + b + 1, 0, T), jj] - S_l[np.clip(ii + a, 0, T), jj]
        ev["truncated"] = pd.array(np.where(ok, hits > 0, False), dtype="boolean")
        ev.loc[~ok, "truncated"] = pd.NA
    ev["n_same_day"] = ev.groupby(["ticker", "day0"], dropna=False)["ticker"].transform("size")
    return ev


# ---------- chạy trên toàn bộ tin ----------
NEWS_COLUMNS = ["news_id", "ticker", "title", "source", "published_at", "news_type", "news_group"]
SKIP_TYPES = {"auto", "warrant"}  # tín hiệu kỹ thuật SSI tự sinh, chứng quyền: không phải tin của doanh nghiệp


def load_news(storage: Storage | None = None, workers: int = 16) -> pd.DataFrame:
    st = storage or get_storage()
    keys = [k for k in st.list("processed/news/") if k.endswith(".parquet")]

    def one(k: str) -> pd.DataFrame:
        df = st.read_parquet(k)
        return df[[c for c in NEWS_COLUMNS if c in df]]

    with ThreadPoolExecutor(workers) as pool:
        parts = [p for p in pool.map(one, keys) if len(p)]
    news = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=NEWS_COLUMNS)
    return news[~news["news_type"].isin(SKIP_TYPES) & news["published_at"].notna()].reset_index(drop=True)


def build(storage: Storage | None = None) -> pd.DataFrame:
    st = storage or get_storage()
    news = load_news(st)
    start = pd.to_datetime(news["published_at"]).min().tz_localize(None) - pd.DateOffset(years=1)
    mkt = Market.load(start=start, tickers=sorted(news["ticker"].astype(str).unique()))
    out = study(news, mkt)
    st.write_parquet(paths.EVENTS_NEWS, out)
    log.info("%d tin → %d có CAR[0,+3] → %s", len(out), out["car_0_3"].notna().sum(), paths.EVENTS_NEWS)
    return out


def summary(ev: pd.DataFrame, by: str = "news_type", min_n: int = 30) -> pd.DataFrame:
    """Kiểm tra hợp lý: CAR trung bình/trung vị theo loại tin (chỉ tin không trùng ngày, không bị trần/sàn chặn)."""
    clean = ev[(ev["n_same_day"] == 1) & ev["car_0_3"].notna()]
    g = clean.groupby(by)
    out = pd.DataFrame(
        {
            "n": g.size(),
            "car_m5_m1": g["car_m5_m1"].mean(),
            "car_0_0": g["car_0_0"].mean(),
            "car_0_3": g["car_0_3"].mean(),
            "median_0_3": g["car_0_3"].median(),
            "pos_0_3": g["car_0_3"].apply(lambda s: (s > 0).mean()),
            "car_0_20": g["car_0_20"].mean(),
            "abn_value": g["abn_value"].median(),
            "truncated": g["truncated"].mean(),
        }
    )
    return out[out["n"] >= min_n].sort_values("car_0_3")


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--summary-only", action="store_true", help="Chỉ in bảng theo loại tin từ kết quả đã có")
    args = ap.parse_args(argv)
    setup_logging(to_file=False)
    ev = get_storage().read_parquet(paths.EVENTS_NEWS) if args.summary_only else build()
    with pd.option_context("display.width", 200, "display.max_columns", 20, "display.float_format", "{:.4f}".format):
        log.info("Theo loại tin (không trùng ngày, n ≥ 30):\n%s", summary(ev))


if __name__ == "__main__":
    main()
