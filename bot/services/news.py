"""Tin tức cho bot — đọc processed/news (+ processed/news_pdf để chấm độ tin cậy), không import telegram."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from core import paths
from core.storage import Storage, get_cached_storage
from pipelines import credibility as C

COLUMNS = ["news_id", "ticker", "published_at", "source", "title", "url", "pdf_url"]


@dataclass(frozen=True)
class NewsItem:
    published_at: datetime
    source: str
    title: str
    url: str | None
    pdf_url: str | None
    tier: str = C.UNVERIFIED  # official ✅ · verified 🟢 · unverified ⚪ (pipelines/credibility)

    @property
    def badge(self) -> str:
        return C.BADGE[self.tier]

    @property
    def official(self) -> bool:
        return self.tier == C.OFFICIAL


def has_news(ticker: str, storage: Storage | None = None) -> bool:
    try:
        key = paths.news_processed(ticker)
    except ValueError:  # chuỗi người dùng gõ không phải mã hợp lệ
        return False
    return (storage or get_cached_storage()).exists(key)


def _http(u) -> str | None:
    return u if isinstance(u, str) and u.startswith("http") else None


def latest(ticker: str, n: int = 8, storage: Storage | None = None) -> list[NewsItem]:
    """`n` tin mới nhất của một mã (mới nhất trước), bỏ tín hiệu tự sinh không có tiêu đề."""
    storage = storage or get_cached_storage()
    key = paths.news_processed(ticker)
    if not storage.exists(key):
        return []
    df = storage.read_parquet(key, columns=COLUMNS)
    df = df[df["title"].fillna("").str.strip() != ""]
    df = df.sort_values("published_at", ascending=False).head(n)
    pdf = C.read_pdf_results(ticker, storage)
    names = C.company_names(storage) if pdf is not None else None  # tên công ty chỉ cần khi có PDF đã đọc
    df = C.annotate(df, pdf, names)
    return [
        NewsItem(
            published_at=r.published_at.to_pydatetime(),
            source=str(r.source or "Khác"),
            title=str(r.title),
            url=_http(r.url),
            pdf_url=_http(r.pdf_url),
            tier=r.tier,
        )
        for r in df.itertuples()
    ]
