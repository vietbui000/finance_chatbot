"""Dữ liệu cho thẻ /tongquan (ARCHITECTURE §8.2) — ghép giá, kỹ thuật, thị trường, rủi ro, BCTC, tin.

Không import telegram.

Mỗi phần độc lập: thiếu dữ liệu phần nào (vd. chưa chạy task `build_market`, mã chưa có BCTC) thì phần đó là None,
thẻ vẫn hiện các phần còn lại. Mục dự báo chưa có (GĐ 9).
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from bot.services import financials as fin
from bot.services import impact as IM
from bot.services import lights as L
from bot.services import market
from bot.services import signals as SG
from bot.services import technical as tech
from core import calendar, paths, tickers
from core.storage import Storage, get_cached_storage
from features import risk
from pipelines import credibility as C

log = logging.getLogger(__name__)

NEWS_DAYS = 30
STATUS_DAYS = 90
DEFAULT_AMOUNT = 10_000_000
PE_HIGH = 25
MAX_TIPS = 2


@dataclass(frozen=True)
class MarketView:
    date: date
    regime: str
    reason: str
    breadth: float | None
    sector: str | None
    sector_rank: int | None
    sectors: int
    sector_ret_3m: float | None
    sector_pe: float | None = None  # P/E trung vị của ngành (mã có lãi)
    sector_pb: float | None = None


@dataclass(frozen=True)
class NewsLine:
    published_at: pd.Timestamp
    title: str
    news_type: str
    tier: str
    url: str | None


@dataclass
class Overview:
    ticker: str
    price: market.PriceSnapshot
    tech: tech.TechnicalSnapshot | None
    trend: L.Light
    risk_light: L.Light
    risk: risk.RiskProfile | None
    rank_3m: float | None = None
    ret_3m: float | None = None
    market: MarketView | None = None
    financial: fin.FinancialSnapshot | None = None
    news: NewsLine | None = None
    news_impact: IM.EventImpact | None = None  # phản ứng giá + lịch sử của tin đang hiện
    impact_baseline: float | None = None  # mức nền: tin hành chính
    trading_status_news: bool = False
    signals: SG.Assessment = field(default_factory=lambda: SG.Assessment(False, [], 0))
    tips: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)  # khoá glossary cho nút "Giải thích thuật ngữ"


def _safe(name: str, fn, *a, **kw):
    """Một phần lỗi không làm hỏng cả thẻ: ghi log, trả None."""
    try:
        return fn(*a, **kw)
    except Exception:
        log.exception("tongquan: lỗi phần %s", name)
        return None


def _float(x) -> float | None:
    return float(x) if x is not None and pd.notna(x) else None


def _ticker_row(ticker: str, storage: Storage) -> dict | None:
    if not storage.exists(paths.FEATURES_TICKERS):
        return None
    df = storage.read_parquet(paths.FEATURES_TICKERS)
    hit = df[df["ticker"] == ticker]
    return hit.iloc[0].to_dict() if not hit.empty else None


def _market_view(sector: str | None, storage: Storage) -> MarketView | None:
    if not storage.exists(paths.FEATURES_MARKET):
        return None
    m = storage.read_parquet(paths.FEATURES_MARKET).iloc[-1]
    rank = ret = pe = pb = None
    n = 0
    if storage.exists(paths.FEATURES_SECTORS):
        sec = storage.read_parquet(paths.FEATURES_SECTORS)
        n = len(sec)
        hit = sec[sec["sector"] == sector] if sector else sec.iloc[0:0]
        if not hit.empty:
            h = hit.iloc[0]
            rank, ret = int(h["rank"]), float(h["ret_3m_median"])
            pe, pb = _float(h.get("pe_median")), _float(h.get("pb_median"))
    breadth = float(m["breadth"]) if pd.notna(m["breadth"]) else None
    return MarketView(
        pd.Timestamp(m["date"]).date(), m["regime"], m["regime_reason"], breadth, sector, rank, n, ret, pe, pb
    )


def _index(storage: Storage) -> pd.DataFrame | None:
    key = paths.index_processed("VNINDEX")
    return storage.read_parquet(key, columns=["date", "close"]) if storage.exists(key) else None


def _news(ticker: str, today: date, storage: Storage) -> tuple[NewsLine | None, bool]:
    """(tin quan trọng gần nhất trong NEWS_DAYS ngày — ưu tiên ✅, có tin diện cảnh báo/kiểm soát trong 90 ngày?)."""
    key = paths.news_processed(ticker)
    if not storage.exists(key):
        return None, False
    cols = ["news_id", "ticker", "published_at", "title", "source", "url", "pdf_url", "news_type", "news_group"]
    df = storage.read_parquet(key, columns=cols)
    ts = pd.to_datetime(df["published_at"])
    tz = ts.dt.tz
    since_status = pd.Timestamp(today - timedelta(days=STATUS_DAYS), tz=tz)
    status = bool(((df["news_type"] == "trading_status") & (ts >= since_status)).any())
    since = pd.Timestamp(today - timedelta(days=NEWS_DAYS), tz=tz)
    imp = df[(df["news_group"] == "important") & (ts >= since)]
    if imp.empty:
        return None, status
    imp = C.annotate(imp.sort_values("published_at", ascending=False))
    imp["_off"] = imp["tier"] == C.OFFICIAL
    r = imp.sort_values(["_off", "published_at"], ascending=[False, False]).iloc[0]
    url = r["url"] if isinstance(r["url"], str) and r["url"].startswith("http") else None
    return NewsLine(pd.Timestamp(r["published_at"]), str(r["title"]), str(r["news_type"]), r["tier"], url), status


def tips(o: Overview) -> list[str]:
    """ "Người mới nên biết" — luật cố định, tối đa MAX_TIPS câu, theo thứ tự quan trọng."""
    out: list[str] = []
    if o.trading_status_news:
        out.append(
            "Mã có tin về diện cảnh báo/kiểm soát: có thể bị hạn chế giao dịch và không được vay ký quỹ — "
            "đọc kỹ tin trước khi quan tâm."
        )
    r = o.risk
    if r and r.avg_value_20 is not None and r.avg_value_20 < L.VALUE_LOW:
        out.append(
            "Thanh khoản thấp: lệnh lớn có thể khó khớp, giá dễ bị đẩy lên/xuống bởi vài lệnh — "
            "cần bán gấp có thể phải chấp nhận giá xấu."
        )
    if o.signals.flagged:
        sg = o.signals.flagged[0]
        more = (
            f" (và {len(o.signals.flagged) - 1} dấu hiệu khác, xem /kiemtra {o.ticker})"
            if len(o.signals.flagged) > 1
            else ""
        )
        out.append(
            f"Thống kê: {sg.label}. {sg.meaning}. {sg.evidence()}{more}. "
            "Đây là trung bình cả nhóm, không phải dự báo riêng cho mã này."
        )
    f = o.financial
    if f and f.profit_ttm is not None and f.profit_ttm < 0:
        out.append("Công ty đang lỗ 4 quý gần nhất: P/E không có ý nghĩa, giá phụ thuộc nhiều vào kỳ vọng phục hồi.")
    elif f and f.pe and f.pe >= PE_HIGH and not any(sg.key == "ep" for sg in o.signals.flagged):
        out.append(
            f"P/E {f.pe:.0f} khá cao: thị trường đang kỳ vọng lợi nhuận tăng mạnh; "
            "nếu kết quả kinh doanh kém kỳ vọng, giá có thể giảm nhanh."
        )
    if r and r.vol20 is not None and r.vol20 >= L.VOL_HIGH:
        out.append(f"Giá dao động rất mạnh (±{r.vol20:.1f}%/ngày): một tuần có thể lãi/lỗ hai chữ số phần trăm.")
    if r and r.beta is not None and r.beta >= 1.3:
        out.append(f"Beta {r.beta:.1f}: thường lên/xuống mạnh hơn VN-Index khoảng {r.beta:.1f} lần.")
    if o.market and o.market.regime == "GIẢM":
        out.append("Thị trường chung đang giảm: phần lớn cổ phiếu chịu áp lực, kể cả mã có kết quả kinh doanh tốt.")
    return out[:MAX_TIPS]


def build(ticker: str, storage: Storage | None = None, today: date | None = None) -> Overview | None:
    """None nếu mã không có dữ liệu giá."""
    storage = storage or get_cached_storage()
    today = today or calendar.now().date()
    key = paths.price_processed(ticker)
    if not storage.exists(key):
        return None
    # Mỗi lần đọc kho (MinIO) mất ~1 s: đọc các nguồn độc lập song song, chỉ BCTC phải chờ giá
    with ThreadPoolExecutor(7) as pool:
        f_df = pool.submit(market.load_prices, ticker, storage)
        f_idx = pool.submit(_safe, "VN-Index", _index, storage)
        f_row = pool.submit(_safe, "xếp hạng", _ticker_row, ticker, storage)
        f_mv = pool.submit(_safe, "thị trường", _market_view, tickers.sector_of(ticker), storage)
        f_news = pool.submit(_safe, "tin", _news, ticker, today, storage)
        f_imp = pool.submit(_safe, "tác động tin", IM.ticker_impact, ticker, storage, today)
        df = f_df.result()
        if df.empty:
            return None
        price = market.snapshot(ticker, df)
        f_fs = pool.submit(
            _safe, "BCTC", fin.snapshot, ticker, storage=storage, price=price.close, price_date=price.date
        )
        ts = _safe("kỹ thuật", tech.snapshot, ticker, df)
        prof = _safe("rủi ro", risk.profile, df, f_idx.result())
        row = f_row.result() or {}
        mv = f_mv.result()
        news, status = f_news.result() or (None, False)
        fs = f_fs.result()
        timp = f_imp.result()
    rank = row.get("rank_3m") if row.get("active") else None
    ret3 = row.get("ret_3m")

    mas = {m.n: m.value for m in ts.mas} if ts else {}
    trend = L.trend_light(L.trend_checks(price.close, mas.get(50), mas.get(200), ret3, rank))
    factors = L.risk_factors(
        prof.vol20 if prof else None,
        prof.max_drawdown_1y if prof else None,
        prof.avg_value_20 if prof else None,
        status,
        prof.sessions if prof else None,
    )
    o = Overview(
        ticker=ticker,
        price=price,
        tech=ts,
        trend=trend,
        risk_light=L.risk_light(factors, has_data=prof is not None and prof.vol20 is not None),
        risk=prof,
        rank_3m=rank,
        ret_3m=ret3,
        market=mv,
        financial=fs,
        news=news,
        trading_status_news=status,
        signals=SG.assess(row),
    )
    if news is not None and timp is not None:
        o.news_impact = timp.match(news.published_at, news.news_type)
        o.impact_baseline = timp.baseline
    o.tips = tips(o)
    o.terms = (
        ["xuhuong", "ma"]
        + (["pe"] if fs and fs.pe else [])
        + (["var", "beta"] if prof and prof.var95_month else [])
        + ["thanhkhoan"]
        + (["dauhieu"] if o.signals.flagged else [])
        + (["tacdong"] if o.news_impact and o.news_impact.reaction else [])
    )
    return o
