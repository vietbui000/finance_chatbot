"""Dữ liệu cho /tacdong và dòng tác động trong /tongquan (ARCHITECTURE §9.7) — không import telegram.

Hai phần cho mỗi sự kiện gần đây của một mã:
- **Phản ứng thực tế**: event study tính ngay trên giá của mã (ml/event/event_study.py) — không chờ bảng tuần, nên
  tin hôm qua cũng có. CAR[0,+3] (4 phiên) khi đủ phiên, chưa đủ thì [0,+1] hoặc [0,0].
- **Lịch sử loại sự kiện**: dòng tương ứng trong `processed/event_stats.parquet` (ml/event/stats.py), cùng nhóm độ
  lớn và nhóm thanh khoản với mã nếu đủ dữ liệu, không thì lùi dần về cả loại / mọi mức thanh khoản.

Sự kiện có độ lớn (KQKD theo BCTC, sự kiện quyền, giao dịch nội bộ đọc được tiêu đề) dựng bằng đúng các hàm của
ml/event/magnitude.py; tin quan trọng khác dùng thống kê theo loại tin. Tin cùng ngày 0, cùng loại với một sự kiện có
độ lớn thì bỏ (là một sự kiện).

Mức nền: tin hành chính (`admin`) cũng có CAR trung bình âm (~−0,3% [0,+3]) vì mã vừa/nhỏ kém VN-Index — mọi so sánh
hiển thị so với mức này, không so với 0.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np
import pandas as pd

from core import calendar, paths
from core.storage import Storage, get_cached_storage
from ml.event import event_study as ES
from ml.event import magnitude as MG
from ml.event import stats as S

log = logging.getLogger(__name__)

DAYS = 120  # sự kiện trong chừng này ngày gần nhất
WINDOW = "0_3"
WINDOW_SESSIONS = 4
REACTION_WINDOWS = (("0_3", 4), ("0_1", 2), ("0_0", 1))  # ưu tiên cửa sổ dài nhất đã đủ phiên
BASELINE_KIND = "admin"
PRICE_YEARS = 2  # đủ cho 120 phiên ước lượng β + cửa sổ sự kiện

# Chiều độ lớn dùng để tra thống kê cho từng loại sự kiện có độ lớn (None = cả loại)
KIND_DIM = {
    "earnings": "sue",
    "cash_dividend": "yield",
    "stock_dividend": "ratio",
    "bonus": "ratio",
    "rights": "ratio",
    "esop": None,
    "insider_trade": "dir_stage",
}
# Loại tin tương ứng với sự kiện có độ lớn (để bỏ tin trùng, và để /tongquan ghép tin với sự kiện)
NEWS_FOR_KIND = {
    "earnings": "earnings",
    "cash_dividend": "dividend_cash",
    "stock_dividend": "dividend_stock",
    "bonus": "dividend_stock",
    "rights": "issuance",
    "esop": "issuance",
    "insider_trade": "insider_trade",
}
_DIMS = {(d.kind, d.name): d for d in S.DIMS}


@dataclass(frozen=True)
class Reaction:
    car: float  # đã trừ phần đi theo thị trường, tỉ lệ (0,024 = +2,4%)
    sessions: int  # số phiên tính từ phiên đầu tiên sau tin
    abn_value: float | None  # GTGD phiên đầu / TB 20 phiên trước
    shared: bool = False  # cùng phiên đầu với sự kiện khác của mã → không tách riêng được


@dataclass(frozen=True)
class History:
    mean: float
    pos: float
    n: int
    ci_lo: float | None
    ci_hi: float | None
    same_size: bool  # True: thống kê đúng nhóm độ lớn của sự kiện; False: cả loại

    def versus(self, baseline: float | None) -> int | None:
        """+1 / −1: cao / thấp hơn mức nền rõ rệt (khoảng tin cậy không chứa mức nền); 0: chưa khác rõ."""
        if baseline is None or self.ci_lo is None or self.ci_hi is None:
            return None
        return 1 if self.ci_lo > baseline else -1 if self.ci_hi < baseline else 0


@dataclass(frozen=True)
class EventImpact:
    published_at: pd.Timestamp
    kind: str  # loại sự kiện có độ lớn, hoặc loại tin (news_type)
    structured: bool
    title: str
    detail: str | None  # mô tả độ lớn
    news_type: str  # loại tin tương ứng (để ghép với tin trong /tongquan)
    reaction: Reaction | None
    history: History | None


@dataclass
class TickerImpact:
    ticker: str
    value_20: float | None  # GTGD TB 20 phiên gần nhất
    liq: str  # nhóm thanh khoản dùng để tra thống kê ("all" nếu mã < 1 tỷ/phiên)
    baseline: float | None  # CAR[0,+3] trung bình của tin hành chính, cùng nhóm thanh khoản
    has_stats: bool
    events: list[EventImpact] = field(default_factory=list)

    @property
    def low_liquidity(self) -> bool:
        return self.value_20 is None or self.value_20 < S.MIN_VALUE

    def match(self, published_at: pd.Timestamp, news_type: str) -> EventImpact | None:
        """Sự kiện ứng với một tin (cùng ngày công bố, cùng loại) — cho dòng tin của /tongquan."""
        day = pd.Timestamp(published_at).date()
        for e in self.events:
            if e.published_at.date() == day and e.news_type == news_type:
                return e
        return None


# ---------- thống kê ----------


def load_stats(storage: Storage) -> pd.DataFrame | None:
    if not storage.exists(paths.EVENT_STATS):
        return None
    st = storage.read_parquet(paths.EVENT_STATS)
    return st[st["window"] == WINDOW]


def _row(stats: pd.DataFrame, source: str, kind: str, dim: str, bucket: str, liq: str) -> pd.Series | None:
    m = (
        (stats["source"] == source)
        & (stats["kind"] == kind)
        & (stats["dim"] == dim)
        & (stats["bucket"] == bucket)
        & (stats["liq"] == liq)
        & stats["enough"]
    )
    hit = stats[m]
    return hit.iloc[0] if len(hit) else None


def _opt(x) -> float | None:
    return float(x) if x is not None and pd.notna(x) else None


def history(stats: pd.DataFrame, source: str, kind: str, dim: str | None, bucket: str | None, liq: str):
    """Thống kê đủ dữ liệu cụ thể nhất: nhóm độ lớn → cả loại; nhóm thanh khoản của mã → mọi mức."""
    tries = []
    if dim and bucket:
        tries += [(dim, bucket, liq, True), (dim, bucket, "all", True)]
    tries += [("all", S.ALL, liq, False), ("all", S.ALL, "all", False)]
    for d, b, lq, same in tries:
        r = _row(stats, source, kind, d, b, lq)
        if r is not None:
            return History(float(r["mean"]), float(r["pos"]), int(r["n"]), _opt(r["ci_lo"]), _opt(r["ci_hi"]), same)
    return None


def baseline(stats: pd.DataFrame, liq: str) -> float | None:
    for lq in (liq, "all"):
        r = _row(stats, "news", BASELINE_KIND, "all", S.ALL, lq)
        if r is not None:
            return float(r["mean"])
    return None


# ---------- sự kiện của một mã ----------


def _naive(d: pd.Series) -> pd.Series:
    d = pd.to_datetime(d)
    return (d.dt.tz_convert(calendar.TZ).dt.tz_localize(None) if d.dt.tz is not None else d).dt.normalize()


def market(ticker: str, prices: pd.DataFrame, index: pd.DataFrame) -> ES.Market:
    """Market một mã theo lịch phiên VN-Index (cho ES.study)."""
    idx = index.assign(date=_naive(index["date"])).drop_duplicates("date").sort_values("date")
    cal = pd.DatetimeIndex(idx["date"])
    px = prices.assign(date=_naive(prices["date"])).drop_duplicates("date", keep="last").set_index("date")
    close = px["close"].where(px["volume"] > 0) if "volume" in px else px["close"]  # phiên không khớp lệnh → trống
    value = px["value"] if "value" in px else None
    return ES.Market(
        cal=cal,
        close=pd.DataFrame({ticker: close.reindex(cal)}).astype(float),
        index_close=pd.Series(idx["close"].to_numpy(float), index=cal),
        value=None if value is None else pd.DataFrame({ticker: value.reindex(cal)}).astype(float),
    )


def _read(storage: Storage, key: str, **kw) -> pd.DataFrame | None:
    return storage.read_parquet(key, **kw) if storage.exists(key) else None


def _structured(ticker: str, news: pd.DataFrame, storage: Storage, since: pd.Timestamp) -> pd.DataFrame:
    parts = []
    pit_all = _read(storage, paths.FUNDAMENTAL_PIT)
    pit = pit_all[pit_all["ticker"] == ticker] if pit_all is not None else None
    if pit is not None and len(pit):
        parts.append(MG.earnings_events(pit))
    ca = _read(storage, paths.corporate_actions(ticker))
    if ca is not None and len(ca):
        ca = ca.assign(ticker=ticker)
        ca = ca[pd.to_datetime(ca["public_date"]) >= since]
        if len(ca):
            parts.append(MG.corporate_events(ca, storage))
    if len(news):
        if pit is not None and len(pit):
            parts.append(MG.insider_events(news, pit))
        else:
            n = news[news["news_type"] == "insider_trade"]
            parsed = pd.DataFrame(
                n["title"].map(MG.parse_insider).tolist(), index=n.index, columns=["direction", "stage", "qty"]
            )
            ins = pd.concat([n[["ticker", "published_at", "title", "news_id"]], parsed], axis=1)
            parts.append(ins[ins["direction"].notna()].assign(kind="insider_trade", pct_shares=np.nan))
    parts = [p.assign(published_at=MG.naive_vn(p["published_at"])) for p in parts if len(p)]
    if not parts:
        return pd.DataFrame(columns=["ticker", "kind", "published_at"])
    ev = pd.concat(parts, ignore_index=True)
    return ev[ev["published_at"] >= since].reset_index(drop=True)


def _num(x: float, nd: int = 1) -> str:
    return f"{x:,.{nd}f}".replace(",", "X").replace(".", ",").replace("X", ".")


SUE_TEXT = {
    "> 2": "lợi nhuận quý cao hơn nhiều so với cùng kỳ",
    "0,5…2": "lợi nhuận quý cao hơn cùng kỳ",
    "−0,5…0,5": "lợi nhuận quý xấp xỉ cùng kỳ",
    "−2…−0,5": "lợi nhuận quý thấp hơn cùng kỳ",
    "≤ −2": "lợi nhuận quý thấp hơn nhiều so với cùng kỳ",
}


def detail(e: dict) -> str | None:
    """Mô tả độ lớn bằng lời cho một sự kiện có độ lớn."""
    k = e.get("kind")
    g = lambda c: _opt(e.get(c))  # noqa: E731
    if k == "earnings":
        parts = []
        b = S.bucket_of(e, _DIMS[("earnings", "sue")])
        if b:
            parts.append(SUE_TEXT.get(b, ""))
        if (gr := g("growth")) is not None:
            parts.append(f"LN 4 quý {'+' if gr >= 0 else '−'}{_num(abs(gr) * 100, 0)}% so với cùng kỳ")
        return " · ".join(p for p in parts if p) or None
    if k == "cash_dividend" and (c := g("cash")) is not None:
        y = g("yield")
        return f"{_num(c, 0)} đ/cp" + (f", ≈ {_num(y * 100)}% giá" if y is not None else "")
    if k in ("stock_dividend", "bonus", "esop") and (r := g("ratio")) is not None and r > 0:
        return f"tỉ lệ {_num(r * 100, 0)}%"
    if k == "rights" and (r := g("ratio")) is not None:
        s = f"tỉ lệ {_num(r * 100, 0)}%"
        if (p := g("rights_price")) is not None:
            s += f", giá mua {_num(p, 0)} đ"
        if (d := g("discount")) is not None and d > 0:
            s += f" (thấp hơn thị giá {_num(d * 100, 0)}%)"
        return s
    if k == "insider_trade" and e.get("direction"):
        verb = "mua" if e["direction"] == "buy" else "bán"
        stage = {"registered": "đăng ký ", "done": "đã ", "zero": "đã "}.get(e.get("stage") or "", "")
        s = f"{stage}{verb}"
        if (q := g("qty")) is not None:
            s += f" {_num(q, 0)} cp"
        if (p := g("pct_shares")) is not None and p > 0:
            s += " (< 0,01% số cổ phiếu)" if p < 1e-4 else f" (≈ {_num(p * 100, 2)}% số cổ phiếu)"
        return s
    return None


def _reaction(r: dict) -> Reaction | None:
    for w, n in REACTION_WINDOWS:
        if (c := _opt(r.get(f"car_{w}"))) is not None:
            return Reaction(c, n, _opt(r.get("abn_value")), bool((r.get("n_day0") or 1) > 1))
    return None


def _title(r: dict) -> str:
    if r["kind"] == "earnings" and isinstance(r.get("period"), str) and "Q" in r["period"]:
        y, q = r["period"].split("Q")
        return f"Công bố BCTC quý {q}/{y}"
    t = r.get("title")
    return str(t) if isinstance(t, str) and t.strip() else ""


def dedupe(events: pd.DataFrame) -> pd.DataFrame:
    """Bỏ tin trùng với sự kiện có độ lớn (cùng ngày 0 và cùng loại, hoặc chính tin nội bộ đã đọc), rồi giữ một tin
    mỗi loại mỗi ngày 0. Thêm cột `news_type` (loại tin tương ứng của sự kiện có độ lớn). Mới nhất trước."""
    ev = events.copy()
    st = ev["structured"].astype(bool)
    ev["news_type"] = np.where(st, ev["kind"].map(NEWS_FOR_KIND), ev["kind"])
    key = pd.Series(list(zip(ev["day0"], ev["news_type"], strict=True)), index=ev.index)
    # Ngày công bố lệch ≤ 1 ngày cũng là một sự kiện: BCTC không có giờ (coi như trong phiên) còn tin về chính nó
    # đăng sau 14:45 thì ngày 0 rơi sang phiên sau.
    day = pd.to_datetime(ev["published_at"]).dt.normalize()
    st_days = zip(day[st], ev.loc[st, "news_type"], strict=True)
    near = {(d + pd.Timedelta(days=k), t) for d, t in st_days for k in (-1, 0, 1)}
    by_day = pd.Series(list(zip(day, ev["news_type"], strict=True)), index=ev.index).isin(near)
    ids = ev["news_id"] if "news_id" in ev else pd.Series(None, index=ev.index, dtype=object)
    dup = ~st & (key.isin(set(key[st])) | by_day | (ids.notna() & ids.isin(set(ids[st].dropna()))))
    ev = ev[~dup].sort_values("published_at", ascending=False, kind="stable")
    return ev.drop_duplicates(["day0", "news_type", "structured"], keep="first")


def ticker_impact(
    ticker: str,
    storage: Storage | None = None,
    today: date | None = None,
    days: int = DAYS,
    prices: pd.DataFrame | None = None,
    index: pd.DataFrame | None = None,
) -> TickerImpact | None:
    """Sự kiện của mã trong `days` ngày gần nhất (mới nhất trước) kèm phản ứng + lịch sử. None nếu không có giá."""
    storage = storage or get_cached_storage()
    today = today or calendar.now().date()
    since = pd.Timestamp(today - timedelta(days=days))
    if prices is None:
        prices = _read(storage, paths.price_processed(ticker))
    if index is None:
        index = _read(storage, paths.index_processed("VNINDEX"), columns=["date", "close"])
    if prices is None or prices.empty or index is None or index.empty:
        return None
    start = since - pd.DateOffset(years=PRICE_YEARS)
    prices = prices[_naive(prices["date"]) >= start]
    index = index[_naive(index["date"]) >= start]

    news = _read(storage, paths.news_processed(ticker))
    if news is not None and len(news):
        news = news[~news["news_type"].isin(ES.SKIP_TYPES) & news["published_at"].notna()]
        news = news.assign(ticker=ticker)
        news = news[MG.naive_vn(news["published_at"]) >= since]
    else:
        news = pd.DataFrame(columns=["news_id", "ticker", "published_at", "title", "news_type", "news_group"])

    structured = _structured(ticker, news, storage, since).assign(structured=True)
    important = news[news["news_group"] == "important"] if "news_group" in news else news.iloc[0:0]
    plain = important.assign(kind=important["news_type"], published_at=MG.naive_vn(important["published_at"]))
    plain = plain.assign(structured=False)
    parts = [p for p in (structured, plain) if len(p)]
    events = pd.concat(parts, ignore_index=True) if parts else structured
    if events.empty:
        events = events.assign(day0=pd.Series(dtype="datetime64[ns]"))
    else:
        events = ES.study(events, market(ticker, prices, index))

    events = dedupe(events)
    events["n_day0"] = events.groupby("day0", dropna=False)["kind"].transform("size")

    vals = prices.loc[prices.get("volume", pd.Series(1, index=prices.index)) > 0, "value"].tail(ES.VALUE_LOOKBACK)
    value_20 = float(vals.mean()) if len(vals) else None
    liq_s = S.liquidity_group(pd.Series([value_20]))
    liq = liq_s.iloc[0] if pd.notna(liq_s.iloc[0]) else "all"
    stats = load_stats(storage)
    out = TickerImpact(ticker, value_20, liq, baseline(stats, liq) if stats is not None else None, stats is not None)

    for _, r in events.iterrows():
        e = r.to_dict()
        hist = None
        if stats is not None:
            if e["structured"]:
                dim_name = KIND_DIM.get(e["kind"])
                bucket = S.bucket_of(e, _DIMS[(e["kind"], dim_name)]) if dim_name else None
                hist = history(stats, "structured", e["kind"], dim_name, bucket, liq)
            else:
                hist = history(stats, "news", e["kind"], None, None, liq)
        out.events.append(
            EventImpact(
                published_at=pd.Timestamp(e["published_at"]),
                kind=str(e["kind"]),
                structured=bool(e["structured"]),
                title=_title(e),
                detail=detail(e) if e["structured"] else None,
                news_type=str(e["news_type"]),
                reaction=_reaction(e),
                history=hist,
            )
        )
    return out
