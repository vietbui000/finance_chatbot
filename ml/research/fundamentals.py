"""Số liệu BCTC **theo thời điểm công bố** cho nghiên cứu yếu tố định giá / chất lượng (ARCHITECTURE §9.1–9.2).

    python -m ml.research.fundamentals          # dựng features/fundamental/pit.parquet (~vài phút với MinIO)

Mỗi dòng: một mã, một quý (chỉ BCTC quý, nguồn có từ 2018). Cột:
- `known_from`: phiên đầu tiên được dùng dòng này = phiên **sau** ngày công bố muộn nhất của mọi quý tham gia tính
  (TTM cần 4 quý, độ ổn định 8 quý…) — không bao giờ dùng số liệu trước khi thị trường biết.
- `ttm_profit` (LNST cổ đông mẹ 4 quý), `ttm_revenue`, `ttm_gross` (lợi nhuận gộp, chỉ DN thường), `equity`,
  `avg_equity` (TB 5 quý), `borrowings` (vay ngắn + dài hạn, chỉ DN thường), `roe_std8` (độ lệch chuẩn ROE quý,
  8 quý), `sue` (LN quý − cùng quý năm trước, chia độ lệch chuẩn của chênh lệch đó trong 8 quý trước).
- `mcap_pe`, `adj_pe`: vốn hoá và giá điều chỉnh tại ngày cuối kỳ. Vốn hoá ngày t = `mcap_pe` × adj_t / `adj_pe`
  (tự đúng qua chia tách / cổ tức cổ phiếu). **Không** dùng `marketCap`/`pe` của nguồn: lệch > 2% so với
  giá gốc × số cổ phiếu ở hầu hết các kỳ (kiểm 08/12/2026: FPT, HPG, VCB).

Giới hạn còn lại: số liệu là bản mới nhất của nguồn — nếu doanh nghiệp điều chỉnh hồi tố, bản cũ đã mất
(raw/financials chỉ giữ từ lần tải đầu). Ngày công bố của nguồn đôi khi là ngày của bản soát xét (muộn hơn) →
thận trọng hơn, không nhìn trước.
"""

from __future__ import annotations

import argparse
import logging
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from core import paths
from core.storage import Storage, get_storage
from pipelines import financials as F

log = logging.getLogger(__name__)

GROSS = "isa5"  # lợi nhuận gộp (DN thường)
BORROWINGS = ("bsa56", "bsa71")  # vay ngắn hạn, vay dài hạn (DN thường)
SHARES = "numberOfSharesMktCap"
COLUMNS = [
    "ticker",
    "ctype",
    "year",
    "quarter",
    "period_end",
    "published_date",
    "known_from",
    "ttm_profit",
    "ttm_revenue",
    "ttm_gross",
    "equity",
    "avg_equity",
    "borrowings",
    "roe_std8",
    "sue",
    "shares",
    "mcap_pe",
    "adj_pe",
]


def _consecutive(idx: pd.Series, n: int) -> pd.Series:
    """True nếu n quý tới dòng hiện tại là liên tiếp."""
    return (idx - idx.shift(n - 1)) == (n - 1)


def ticker_table(
    ticker: str, inc: pd.DataFrame, bs: pd.DataFrame | None, ratio: pd.DataFrame | None, unadj: pd.DataFrame | None
) -> pd.DataFrame:
    """Bảng theo quý cho một mã (các bảng đầu vào là BCTC quý)."""
    ctype = "general"
    if "isb27" in inc.columns or "isb38" in inc.columns:
        ctype = "bank"
    elif any(c.startswith("iss") for c in inc.columns):
        ctype = "securities"
    elif any(c.startswith("isi") for c in inc.columns):
        ctype = "insurance"
    keys = ["year", "quarter"]
    df = inc.sort_values(keys).drop_duplicates(keys, keep="last").reset_index(drop=True)
    rev_col = F.REVENUE[ctype]
    out = df[[*keys, "period_end", "published_date"]].copy()
    profit = df.get(F.PARENT_PROFIT, pd.Series(np.nan, index=df.index)).astype(float)
    revenue = df.get(rev_col, pd.Series(np.nan, index=df.index)).astype(float)
    gross = df.get(GROSS, pd.Series(np.nan, index=df.index)).astype(float) if ctype == "general" else profit * np.nan

    if bs is not None and len(bs):
        b = bs.sort_values(keys).drop_duplicates(keys, keep="last")
        cols = [c for c in (F.EQUITY, *BORROWINGS) if c in b.columns]
        b = b[[*keys, "published_date", *cols]].rename(columns={"published_date": "bs_published"})
        df = df[keys].merge(b, on=keys, how="left")
    else:
        df = df[keys].copy()
    equity = df.get(F.EQUITY, pd.Series(np.nan, index=df.index)).astype(float)
    if ctype == "general" and all(c in df.columns for c in BORROWINGS):
        borrowings = df[list(BORROWINGS)].astype(float).fillna(0.0).sum(axis=1)
    else:
        borrowings = pd.Series(np.nan, index=df.index)
    pub = pd.to_datetime(out["published_date"])
    if "bs_published" in df:
        pub = pd.concat([pub, pd.to_datetime(df["bs_published"])], axis=1).max(axis=1)

    qidx = out["year"] * 4 + out["quarter"]
    c4, c5, c8, c12 = (_consecutive(qidx, n) for n in (4, 5, 8, 12))
    out["ctype"] = ctype
    out["ttm_profit"] = profit.rolling(4).sum().where(c4)
    out["ttm_revenue"] = revenue.rolling(4).sum().where(c4)
    out["ttm_gross"] = gross.rolling(4).sum().where(c4)
    out["equity"] = equity
    out["avg_equity"] = equity.rolling(5).mean().where(c5)
    out["borrowings"] = borrowings
    roe_q = profit / equity.where(equity > 0)
    out["roe_std8"] = roe_q.rolling(8).std().where(c8)
    diff = (profit - profit.shift(4)).where(_consecutive(qidx, 5))
    out["sue"] = diff / diff.shift(1).rolling(8, min_periods=6).std().where(c12)
    # ngày biết được: muộn nhất trong các quý đã dùng (12 quý cho sue)
    ns = pd.Series(pub.to_numpy("datetime64[ns]").astype("int64"), index=pub.index).astype(float)
    out["known_pub"] = pd.to_datetime(ns.rolling(12, min_periods=1).max().astype("int64"))

    out["shares"] = np.nan
    if ratio is not None and len(ratio) and SHARES in ratio.columns:
        r = ratio.sort_values(keys).drop_duplicates(keys, keep="last")[[*keys, SHARES]]
        out = out.drop(columns="shares").merge(r.rename(columns={SHARES: "shares"}), on=keys, how="left")
    out["mcap_pe"] = np.nan
    out["adj_pe"] = np.nan
    if unadj is not None and len(unadj):
        u = unadj.sort_values("date")
        d = pd.to_datetime(u["date"]).to_numpy()
        pos = np.searchsorted(d, pd.to_datetime(out["period_end"]).to_numpy(), side="right") - 1
        ok = pos >= 0
        close = np.where(ok, u["close"].to_numpy(float)[np.maximum(pos, 0)], np.nan)
        adj = np.where(ok, u["adj_close"].to_numpy(float)[np.maximum(pos, 0)], np.nan)
        out["mcap_pe"] = close * out["shares"]
        out["adj_pe"] = adj
    out["ticker"] = ticker
    return out


def _one(st: Storage, t: str) -> pd.DataFrame | None:
    inc = F.load("income_statement", "quarter", t, st)
    if inc is None or inc.empty:
        return None
    bs = F.load("balance_sheet", "quarter", t, st)
    ratio = F.load(F.RATIO, "quarter", t, st)
    ukey = paths.price_unadjusted(t)
    unadj = st.read_parquet(ukey, columns=["date", "close", "adj_close"]) if st.exists(ukey) else None
    return ticker_table(t, inc, bs, ratio, unadj)


def known_from(published: pd.Series, cal: pd.DatetimeIndex) -> pd.Series:
    """Phiên đầu tiên **sau** ngày công bố (tin công bố trong ngày coi như biết từ phiên sau)."""
    pos = cal.searchsorted(pd.to_datetime(published).to_numpy(), side="right")
    vals = np.where(pos < len(cal), cal.to_numpy()[np.minimum(pos, len(cal) - 1)], np.datetime64("NaT"))
    return pd.Series(pd.to_datetime(vals), index=published.index)


def build(storage: Storage | None = None, workers: int = 16) -> pd.DataFrame:
    from ml.common import dataset as ds

    st = storage or get_storage()
    t0 = time.monotonic()
    names = sorted(
        k.rsplit("/", 1)[-1].removesuffix(".parquet")
        for k in st.list("processed/financials/income_statement/quarter/")
        if k.endswith(".parquet")
    )

    def one(t: str):
        try:
            return _one(st, t)
        except Exception:
            log.warning("%s: không dựng được số liệu BCTC", t, exc_info=True)
            return None

    with ThreadPoolExecutor(workers) as pool:
        parts = [p for p in pool.map(one, names) if p is not None and len(p)]
    df = pd.concat(parts, ignore_index=True)
    cal = ds.calendar()
    df["known_from"] = known_from(df["known_pub"], cal)
    df = df[COLUMNS].sort_values(["ticker", "known_from", "year", "quarter"], ignore_index=True)
    st.write_parquet(paths.FUNDAMENTAL_PIT, df)
    log.info(
        "BCTC theo thời điểm: %d mã, %d quý (%s → %s), %.0f s",
        df["ticker"].nunique(),
        len(df),
        df["period_end"].min().date(),
        df["period_end"].max().date(),
        time.monotonic() - t0,
    )
    return df


MAX_AGE_DAYS = 200  # quý mới nhất đã biết cũ hơn chừng này (ngừng công bố, huỷ niêm yết) → bỏ trống


def asof_wide(
    table: pd.DataFrame, col: str, cal: pd.DatetimeIndex, tickers: pd.Index, max_age_days: int = MAX_AGE_DAYS
) -> pd.DataFrame:
    """Bảng phiên × mã: giá trị `col` của **quý mới nhất** đã biết tại mỗi phiên (theo `known_from`).
    Quý cũ công bố muộn (sau một quý mới hơn) không đè quý mới hơn. Số liệu cũ quá `max_age_days` → NaN."""
    t = table[table["ticker"].isin(tickers)].dropna(subset=["known_from"])
    t = t.assign(q=t["year"] * 4 + t["quarter"]).sort_values(["ticker", "known_from", "q"])
    t = t[t["q"] >= t.groupby("ticker")["q"].cummax()]  # bỏ quý cũ tới sau quý mới hơn
    t = t.drop_duplicates(["ticker", "known_from"], keep="last")
    w = t.pivot(index="known_from", columns="ticker", values=col)
    w = w.reindex(w.index.union(cal)).ffill().reindex(cal)
    since = t.pivot(index="known_from", columns="ticker", values="known_from")
    since = since.reindex(since.index.union(cal)).ffill().reindex(cal)
    age = (pd.DataFrame(np.broadcast_to(cal.to_numpy()[:, None], since.shape), index=cal, columns=since.columns)
           - since)  # fmt: skip
    w = w.where(age <= pd.Timedelta(days=max_age_days))
    return w.reindex(columns=tickers)


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args(argv)
    setup_logging(to_file=False)
    build()


if __name__ == "__main__":
    main()
