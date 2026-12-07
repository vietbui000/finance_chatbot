"""Tin tức cho bot — đọc processed/news, không import telegram."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from core import paths
from core.storage import Storage, get_cached_storage

# Nguồn công bố thông tin chính thức (sở giao dịch) — phân biệt với báo chí
OFFICIAL_SOURCES = {"HOSE", "HNX", "UPCOM", "UBCKNN", "VSD"}


@dataclass(frozen=True)
class NewsItem:
    published_at: datetime
    source: str
    title: str
    url: str | None
    pdf_url: str | None

    @property
    def official(self) -> bool:
        return self.source.upper() in OFFICIAL_SOURCES


def has_news(ticker: str, storage: Storage | None = None) -> bool:
    try:
        key = paths.news_processed(ticker)
    except ValueError:  # chuỗi người dùng gõ không phải mã hợp lệ
        return False
    return (storage or get_cached_storage()).exists(key)


def latest(ticker: str, n: int = 8, storage: Storage | None = None) -> list[NewsItem]:
    """`n` tin mới nhất của một mã (mới nhất trước)."""
    storage = storage or get_cached_storage()
    key = paths.news_processed(ticker)
    if not storage.exists(key):
        return []
    cols = ["published_at", "source", "title", "url", "pdf_url"]
    df = storage.read_parquet(key, columns=cols).sort_values("published_at", ascending=False).head(n)
    return [
        NewsItem(
            published_at=r.published_at.to_pydatetime(),
            source=str(r.source or "Khác"),
            title=str(r.title),
            url=r.url if isinstance(r.url, str) and r.url.startswith("http") else None,
            pdf_url=r.pdf_url if isinstance(r.pdf_url, str) and r.pdf_url.startswith("http") else None,
        )
        for r in df.itertuples()
    ]
