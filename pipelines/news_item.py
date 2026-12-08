"""Xử lý **từng tin một** — dùng trong phiên (GĐ 6 `realtime/news_worker`), cùng luật với chạy hàng loạt cuối ngày.

Ba bước, tách ra để bước chậm (OCR) chạy trong tiến trình con mà không chặn vòng lặp asyncio (ARCHITECTURE §7.3):

    item = prepare(row)                      # nhanh, không mạng: chuẩn hoá, phân loại, tier tạm theo nguồn
    if item.needs_pdf:                       # ✅ đã là tier cuối → có thể gửi cảnh báo ngay, không chờ OCR
        pdf = news_pdf.process_one(...)      # chậm: tải + OCR — chạy trong tiến trình con / executor
        item = complete(item, pdf)           # tier cuối (🟢 cần nội dung PDF), doc_match
    save([item, ...])                        # gom nhiều tin rồi ghi processed/news + processed/news_pdf

    handle(row, client=...)                  # cả ba bước, đồng bộ — cho test và chạy tay

`row` là một tin theo cột của processed/news (pipelines/news.COLUMNS); tối thiểu news_id, ticker, title,
published_at, source, url, pdf_url — cột thiếu để trống, news_type/news_group tự phân loại nếu chưa có.
Tin SSI dạng thô → `from_ssi()`. Nguồn công bố thông tin của sở (sẽ thêm) chỉ cần tạo `row` cùng cột.

Idempotent: `save` gộp theo news_id (pipelines/news.merge, news_pdf.save_results) nên ghi lại cùng tin
không tạo bản trùng; `prepare(..., storage=)` lấy lại kết quả PDF đã có cuối cùng (status FINAL) để không tải/OCR lại.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime

import pandas as pd

from core import paths
from core.calendar import TZ
from core.storage import Storage, get_storage
from pipelines import credibility as C
from pipelines import news as N
from pipelines import news_pdf as P
from pipelines import news_types as T
from pipelines.cleaning import pdf_extractor as X
from sources.pdf import PdfClient


@dataclass(frozen=True)
class NewsItem:
    row: dict  # một dòng processed/news
    credibility: C.Assessment
    needs_pdf: bool  # còn phải tải + đọc PDF
    pdf: dict | None = None  # một dòng processed/news_pdf (kết quả mới hoặc đã có)
    pdf_new: bool = False  # `pdf` vừa được làm, chưa ghi

    @property
    def news_id(self) -> str:
        return str(self.row["news_id"])

    @property
    def ticker(self) -> str:
        return str(self.row["ticker"])

    @property
    def tier(self) -> str:
        return self.credibility.tier

    @property
    def final(self) -> bool:
        """Tier không còn đổi: đã đọc PDF xong hoặc không cần PDF. Tin ✅ thì tier cuối ngay từ đầu."""
        return not self.needs_pdf or self.tier == C.OFFICIAL

    @property
    def pdf_row(self) -> dict:
        """Tham số cho news_pdf.process_one."""
        return {"news_id": self.news_id, "ticker": self.ticker, "pdf_url": self.row.get("pdf_url")}


def from_ssi(raw: Mapping, ticker: str, received_at: datetime | None = None) -> dict | None:
    """Một tin thô của API tin SSI → `row` (None nếu thiếu giờ công bố)."""
    df = N.normalize([dict(raw)], ticker, "ssi", received_at)
    return df.iloc[0].to_dict() if not df.empty else None


def _row(row: Mapping) -> dict:
    out = {c: row.get(c) for c in N.COLUMNS}
    if not out["news_id"] or not out["ticker"]:
        raise ValueError("Tin thiếu news_id hoặc ticker")
    out["news_id"], out["ticker"] = str(out["news_id"]), str(out["ticker"]).upper()
    if not out["news_type"] or not out["news_group"]:
        cat = out["category"] if isinstance(out["category"], str) else None
        out["news_type"], out["news_group"] = T.classify(out["title"], cat)
    return out


def _existing_pdf(ticker: str, news_id: str, storage: Storage) -> dict | None:
    df = P.load(ticker, storage)
    hit = df[df["news_id"] == news_id]
    return hit.iloc[-1].to_dict() if not hit.empty else None


def prepare(
    row: Mapping,
    *,
    names: Iterable[str] = (),
    storage: Storage | None = None,
    skip_types: Iterable[str] = P.SKIP_TYPES,
) -> NewsItem:
    """Chuẩn hoá + phân loại + tier tạm (chưa đọc PDF). Không gọi mạng.

    `storage`: nếu có, dùng lại kết quả PDF đã có (status cuối, hoặc lỗi tạm đã thử đủ số lần) thay vì tải lại.
    """
    r = _row(row)
    has_pdf = isinstance(r["pdf_url"], str) and bool(r["pdf_url"].strip())
    needs = P.wants_pdf(r, skip_types=skip_types)
    pdf = None
    if needs and storage is not None:
        pdf = _existing_pdf(r["ticker"], r["news_id"], storage)
        if pdf is not None and (pdf["status"] in P.FINAL or int(pdf.get("attempts") or 0) >= P.MAX_ATTEMPTS):
            needs = False
        else:
            pdf = None
    cred = C.assess(r["source"], r["url"], r["ticker"], pdf, names, has_pdf=has_pdf)
    return NewsItem(r, cred, needs, pdf)


def complete(item: NewsItem, pdf: Mapping, *, names: Iterable[str] = ()) -> NewsItem:
    """Gắn kết quả đọc PDF (news_pdf.process_one) và chấm lại tier."""
    pdf = dict(pdf)
    if str(pdf.get("news_id")) != item.news_id:
        raise ValueError(f"Kết quả PDF của tin {pdf.get('news_id')} không thuộc tin {item.news_id}")
    r = item.row
    cred = C.assess(r["source"], r["url"], item.ticker, pdf, names, has_pdf=True)
    return replace(item, credibility=cred, needs_pdf=pdf.get("status") in P.RETRY, pdf=pdf, pdf_new=True)


def handle(
    row: Mapping,
    *,
    client: PdfClient | None = None,
    engine: X.OcrEngine | None = None,
    names: Iterable[str] = (),
    storage: Storage | None = None,
    now: datetime | None = None,
) -> NewsItem:
    """prepare → (tải + đọc PDF nếu cần) → complete, đồng bộ. Không ghi gì: gọi `save` sau."""
    item = prepare(row, names=names, storage=storage)
    if not item.needs_pdf:
        return item
    own = client is None
    client = client or PdfClient()
    try:
        pdf = P.process_one(item.pdf_row, client=client, engine=engine, storage=storage, now=now)
    finally:
        if own:
            client.close()
    return complete(item, pdf, names=names)


def save(items: Iterable[NewsItem], storage: Storage | None = None) -> int:
    """Ghi các tin vào processed/news và kết quả PDF mới vào processed/news_pdf, theo từng mã. Trả về số tin mới.

    Gọi theo lô (vd. mỗi 5 phút): mỗi mã đọc + ghi lại cả bảng một lần.
    """
    storage = storage or get_storage()
    items = list(items)
    if not items:
        return 0
    added = 0
    rows = pd.DataFrame([it.row for it in items])
    for t, part in rows.groupby("ticker", sort=False):
        key = paths.news_processed(t)
        old = storage.read_parquet(key) if storage.exists(key) else N.empty()
        new = N.merge(old, _typed_news(part))
        added += len(new) - len(old)
        storage.write_parquet(key, new)
    fresh = [it.pdf for it in items if it.pdf is not None and it.pdf_new]
    tables = {t: P.load(t, storage) for t in {str(r["ticker"]) for r in fresh}}
    seen = {(str(r.news_id), r.processed_at) for df in tables.values() for r in df.itertuples()}
    fresh = [r for r in fresh if (str(r["news_id"]), r.get("processed_at")) not in seen]  # đã ghi lần trước
    P.save_results(fresh, storage, tables)
    return added


def _typed_news(part: pd.DataFrame) -> pd.DataFrame:
    """Đưa các dòng về đúng kiểu cột của processed/news trước khi gộp."""
    out = part.reindex(columns=N.COLUMNS)
    for c in ("published_at", "updated_at", "received_at"):
        ts = pd.to_datetime(out[c])
        ts = ts.dt.tz_localize(TZ) if ts.dt.tz is None else ts.dt.tz_convert(TZ)
        out[c] = ts.astype(N._TS_DTYPE)
    return out
