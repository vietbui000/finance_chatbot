"""Sự kiện có độ lớn (ARCHITECTURE §9.7, bước 2) — để thống kê tác động theo **loại × độ lớn**, không chỉ theo loại.

Độ lớn lấy từ dữ liệu có cấu trúc khi có (đáng tin hơn đọc chữ):
- `earnings`: mỗi quý BCTC theo ngày công bố (`features/fundamental/pit.parquet`, ml/research/fundamentals.py) —
  `sue` (LN quý − cùng quý năm trước, chuẩn hoá) và `growth` (LN 4 quý so với 4 quý trước đó; trống nếu nền ≤ 0).
  Ngày sự kiện = `published_date` (không có giờ → coi như trước 14:45, ngày 0 là chính ngày đó; nếu công bố sau giờ
  thì phản ứng rơi vào ngày +1 — vẫn nằm trong CAR[0,+1], [0,+3]).
- `cash_dividend`, `stock_dividend`, `bonus`, `rights`, `esop`: sự kiện quyền (`processed/corporate_actions/`),
  ngày sự kiện = `public_date`. `yield` = cổ tức tiền / giá gốc phiên trước ngày công bố; `ratio` = tỉ lệ cổ phiếu
  nhận thêm; `discount` = 1 − giá mua quyền / giá gốc.
- `insider_trade`: từ tiêu đề tin (`direction` mua/bán, `stage` đăng ký / đã thực hiện, `pct_shares` = số cổ phiếu /
  số cổ phiếu lưu hành gần nhất đã biết). Tiêu đề không ghi chiều / số lượng → trống.

    python -m ml.event.magnitude      # dựng bảng + event study → features/events/structured.parquet, in kiểm tra hợp lý
"""

from __future__ import annotations

import argparse
import logging
import re
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from core import paths
from core.calendar import TZ
from core.storage import Storage, get_storage
from ml.event import event_study as ES

log = logging.getLogger(__name__)

CA_KINDS = ("cash_dividend", "stock_dividend", "bonus", "rights", "esop")


def naive_vn(ts: pd.Series) -> pd.Series:
    """Giờ Việt Nam, bỏ múi giờ (gộp được tin có múi giờ với ngày công bố BCTC / sự kiện quyền không có giờ)."""
    t = pd.to_datetime(ts)
    if t.dt.tz is not None:
        t = t.dt.tz_convert(TZ).dt.tz_localize(None)
    return t.astype("datetime64[ns]")


MIN_VALUE = 1e9  # thống kê chỉ dùng mã có GTGD TB 20 phiên trước tin ≥ 1 tỷ (mã nhỏ hơn: giá ít ý nghĩa)

# ---------- KQKD ----------


def earnings_events(pit: pd.DataFrame) -> pd.DataFrame:
    p = pit.sort_values(["ticker", "period_end"]).copy()
    g = p.groupby("ticker")
    prev = g["ttm_profit"].shift(4)
    same_gap = (p["period_end"] - g["period_end"].shift(4)).dt.days.between(350, 380)  # đúng 4 quý trước
    p["growth"] = (p["ttm_profit"] / prev - 1).where(same_gap & (prev > 0))
    p = p[p["published_date"].notna()]
    return pd.DataFrame(
        {
            "ticker": p["ticker"].astype(str),
            "kind": "earnings",
            "published_at": pd.to_datetime(p["published_date"]),
            "period": p["year"].astype(int).astype(str) + "Q" + p["quarter"].astype(int).astype(str),
            "sue": p["sue"],
            "growth": p["growth"],
        }
    ).reset_index(drop=True)


# ---------- sự kiện quyền ----------


def load_corporate_actions(storage: Storage | None = None) -> pd.DataFrame:
    st = storage or get_storage()
    keys = [k for k in st.list("processed/corporate_actions/") if k.endswith(".parquet")]

    def one(k: str) -> pd.DataFrame:
        df = st.read_parquet(k)
        return df.assign(ticker=k.rsplit("/", 1)[-1].removesuffix(".parquet")) if len(df) else df

    with ThreadPoolExecutor(16) as pool:
        parts = [p for p in pool.map(one, keys) if len(p)]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def _raw_close_before(events: pd.DataFrame, storage: Storage) -> pd.Series:
    """Giá gốc (chưa điều chỉnh) phiên gần nhất **trước** ngày công bố, cho từng sự kiện."""
    out = pd.Series(np.nan, index=events.index)

    def one(t: str):
        key = paths.price_unadjusted(t)
        if not storage.exists(key):
            return t, None
        px = storage.read_parquet(key, columns=["date", "close"]).dropna()
        return t, px.assign(date=pd.to_datetime(px["date"]).dt.tz_localize(None)).sort_values("date")

    with ThreadPoolExecutor(16) as pool:
        prices = dict(pool.map(one, sorted(events["ticker"].unique())))
    for t, g in events.groupby("ticker"):
        px = prices.get(t)
        if px is None or px.empty:
            continue
        pos = px["date"].searchsorted(pd.to_datetime(g["published_at"]).dt.normalize(), side="left") - 1
        ok = pos >= 0
        out.loc[g.index[ok]] = px["close"].to_numpy()[pos[ok]]
    return out


def corporate_events(ca: pd.DataFrame, storage: Storage | None = None) -> pd.DataFrame:
    st = storage or get_storage()
    c = ca[ca["kind"].isin(CA_KINDS) & ca["public_date"].notna()].copy()
    ev = pd.DataFrame(
        {
            "ticker": c["ticker"].astype(str),
            "kind": c["kind"],
            "published_at": pd.to_datetime(c["public_date"]),
            "ratio": c["ratio"].where(c["kind"] != "cash_dividend"),
            "cash": c["cash"].where(c["kind"] == "cash_dividend"),
            "rights_price": c["rights_price"].where(c["kind"] == "rights"),
            "title": c["title"],
        }
    ).reset_index(drop=True)
    raw = _raw_close_before(ev, st)
    ev["price_before"] = raw
    with np.errstate(divide="ignore", invalid="ignore"):
        ev["yield"] = (ev["cash"] / raw).where(raw > 0)
        ev["discount"] = (1 - ev["rights_price"] / raw).where(raw > 0)
    return ev


# ---------- giao dịch nội bộ (từ tiêu đề) ----------
_DIR = re.compile(r"(?i)(đăng ký|đã|dự kiến)?\s*:?\s*\b(mua|bán)\b")
_QTY = re.compile(r"(?i)(\d[\d.,]*)\s*(triệu|nghìn)?\s*(?:cp|cổ phiếu|cổ phần|ccq)\b")


def parse_insider(title: str | None) -> tuple[str | None, str | None, float | None]:
    """(chiều mua/bán, giai đoạn registered/done/zero, số cổ phiếu) — None nếu tiêu đề không ghi."""
    if not title:
        return None, None, None
    dirs = {m.group(2).lower() for m in _DIR.finditer(title)}
    if len(dirs) != 1:  # không có hoặc có cả mua lẫn bán
        return None, None, None
    direction = "buy" if dirs == {"mua"} else "sell"
    m = _DIR.search(title)
    word = (m.group(1) or "").lower()
    stage = "registered" if word in ("đăng ký", "dự kiến") else ("done" if word == "đã" else None)
    qty = None
    q = _QTY.search(title)
    if q:
        num, unit = q.group(1), (q.group(2) or "").lower()
        if unit:  # "2,5 triệu": dấu phẩy là thập phân
            qty = float(num.replace(".", "").replace(",", ".")) * (1e6 if unit == "triệu" else 1e3)
        else:  # "1.900.000": dấu chấm/phẩy là phân cách nghìn
            qty = float(re.sub(r"[.,]", "", num))
    if qty == 0:
        stage = "zero"  # "đã mua 0 CP": đăng ký nhưng không giao dịch
    return direction, stage, qty


def insider_events(news: pd.DataFrame, pit: pd.DataFrame) -> pd.DataFrame:
    n = news[news["news_type"] == "insider_trade"]
    parsed = pd.DataFrame(n["title"].map(parse_insider).tolist(), index=n.index, columns=["direction", "stage", "qty"])
    ev = pd.concat([n[["ticker", "published_at", "title", "news_id"]], parsed], axis=1)
    ev = ev[ev["direction"].notna()].assign(kind="insider_trade").reset_index(drop=True)
    ev["ticker"] = ev["ticker"].astype(str)
    # số cổ phiếu lưu hành gần nhất đã biết trước ngày tin
    sh = pit[["ticker", "known_from", "shares"]].dropna().sort_values("known_from")
    ev["published_at"] = naive_vn(ev["published_at"])
    left = ev.assign(_when=ev["published_at"]).sort_values("_when")
    right = sh.assign(known_from=pd.to_datetime(sh["known_from"]).astype("datetime64[ns]"))
    m = pd.merge_asof(left, right, left_on="_when", right_on="known_from", by="ticker", direction="backward")
    m["pct_shares"] = (m["qty"] / m["shares"]).where(m["shares"] > 0)
    return m.drop(columns=["_when", "known_from", "shares"]).sort_index()


# ---------- dựng + kiểm tra hợp lý ----------


def build(storage: Storage | None = None, news: pd.DataFrame | None = None) -> pd.DataFrame:
    """`news`: tin đã tải (vd. kết quả event_study.build) — truyền vào để khỏi đọc lại mọi file tin."""
    st = storage or get_storage()
    pit = st.read_parquet(paths.FUNDAMENTAL_PIT)
    news = ES.load_news(st) if news is None else news
    parts = [
        earnings_events(pit),
        corporate_events(load_corporate_actions(st), st),
        insider_events(news, pit),
    ]
    events = pd.concat([p.assign(published_at=naive_vn(p["published_at"])) for p in parts], ignore_index=True)
    events = events[events["published_at"].dt.year >= 2015].reset_index(drop=True)
    start = pd.Timestamp("2014-01-01")
    mkt = ES.Market.load(start=start, tickers=sorted(events["ticker"].unique()))
    out = ES.study(events, mkt)
    st.write_parquet(paths.EVENTS_STRUCTURED, out)
    log.info("%d sự kiện có độ lớn → %s", len(out), paths.EVENTS_STRUCTURED)
    return out


def _bucket_table(ev: pd.DataFrame, col: str, bins=None, labels=None) -> pd.DataFrame:
    """CAR theo khoảng giá trị của `col` (`bins`) hoặc theo từng giá trị (không có `bins`)."""
    key = pd.cut(ev[col], bins=bins, labels=labels) if bins is not None else ev[col]
    g = ev.assign(_b=key).groupby("_b", observed=True)
    return pd.DataFrame(
        {
            "n": g.size(),
            "car_m5_m1": g["car_m5_m1"].mean(),
            "car_0_3": g["car_0_3"].mean(),
            "median_0_3": g["car_0_3"].median(),
            "pos_0_3": g["car_0_3"].apply(lambda s: (s > 0).mean()),
            "car_0_20": g["car_0_20"].mean(),
            "median_0_20": g["car_0_20"].median(),
        }
    ).rename_axis(col)


def sanity(ev: pd.DataFrame, min_value: float = MIN_VALUE) -> dict[str, pd.DataFrame]:
    """Bảng theo độ lớn — mã đủ thanh khoản, tin không trùng ngày, có CAR[0,+3]."""
    e = ev[(ev["value_20"] >= min_value) & ev["car_0_3"].notna()]
    one = e[e["n_same_day"] == 1]
    out = {}
    earn = e[e["kind"] == "earnings"]
    out["earnings × sue"] = _bucket_table(
        earn, "sue", [-np.inf, -2, -0.5, 0.5, 2, np.inf], ["≤ −2", "−2…−0,5", "−0,5…0,5", "0,5…2", "> 2"]
    )
    out["earnings × tăng trưởng LN 4 quý"] = _bucket_table(
        earn, "growth", [-np.inf, -0.3, 0, 0.2, 0.5, np.inf], ["≤ −30%", "−30…0%", "0…20%", "20…50%", "> 50%"]
    )
    out["cổ tức tiền × tỉ suất"] = _bucket_table(
        one[one["kind"] == "cash_dividend"], "yield", [0, 0.02, 0.04, 0.07, np.inf], ["< 2%", "2–4%", "4–7%", "≥ 7%"]
    )
    for kind, name in (("stock_dividend", "cổ tức cổ phiếu"), ("bonus", "cổ phiếu thưởng"), ("rights", "quyền mua")):
        out[f"{name} × tỉ lệ"] = _bucket_table(
            one[one["kind"] == kind], "ratio", [0, 0.1, 0.3, 0.6, np.inf], ["< 10%", "10–30%", "30–60%", "≥ 60%"]
        )
    out["quyền mua × chiết khấu"] = _bucket_table(
        one[one["kind"] == "rights"], "discount", [-np.inf, 0, 0.3, 0.6, 1], ["≤ 0", "0–30%", "30–60%", "> 60%"]
    )
    ins = one[one["kind"] == "insider_trade"].assign(dir_stage=lambda d: d["direction"] + "/" + d["stage"].fillna("?"))
    out["nội bộ × chiều/giai đoạn"] = _bucket_table(ins, "dir_stage")
    sells = ins[ins["direction"] == "sell"]
    pct_bins, pct_labels = [0, 0.001, 0.01, 0.05, np.inf], ["< 0,1%", "0,1–1%", "1–5%", "≥ 5%"]
    out["nội bộ bán × % cổ phiếu"] = _bucket_table(sells, "pct_shares", pct_bins, pct_labels)
    return out


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--summary-only", action="store_true")
    args = ap.parse_args(argv)
    setup_logging(to_file=False)
    st = get_storage()
    ev = st.read_parquet(paths.EVENTS_STRUCTURED) if args.summary_only else build(st)
    with pd.option_context("display.width", 200, "display.max_columns", 20, "display.float_format", "{:.4f}".format):
        for name, t in sanity(ev).items():
            log.info("%s (GTGD ≥ %g tỷ):\n%s", name, MIN_VALUE / 1e9, t)


if __name__ == "__main__":
    main()
