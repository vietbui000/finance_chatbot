"""Tải PDF đính kèm của tin quan trọng rồi trích nội dung (ARCHITECTURE §6.1, PROJECT_PLAN GĐ3).

    python -m pipelines.news_pdf run                       # mọi mã, tin 3 năm gần, mới nhất trước
    python -m pipelines.news_pdf run --ticker FPT --since 2026-01-01 --limit 50
    python -m pipelines.news_pdf run --workers 4 --keep-pdf
    python -m pipelines.news_pdf stats

Chọn tin: nhóm `important` (pipelines/news_types.py), có `pdf_url`, **trừ KQKD và cổ tức** — số liệu của chúng
đã có từ BCTC (pipelines/financials) và sự kiện quyền (pipelines/corporate_actions); bỏ chúng giảm ~56% số PDF.

Kết quả: processed/news_pdf/{MÃ}.parquet — mỗi tin một dòng (nối với processed/news qua news_id):
    news_id, ticker, pdf_url, status, error, attempts, pdf_sha256, pdf_bytes, pages_total, pages_read,
    ocr_pages, content_source (pdf_text | pdf_ocr | pdf_empty), extract_quality (0–1), text, engine, processed_at
Bảng riêng vì `news.merge` chỉ giữ các cột của nó và ghi lại file tin mỗi lần cập nhật.

`status`: ok · not_found / http_error / not_pdf / too_large / bad_pdf (lỗi vĩnh viễn, không thử lại) ·
fetch_error / extract_error (thử lại ở lần chạy sau, tối đa MAX_ATTEMPTS lần).
Tin đã có kết quả cuối thì bỏ qua (idempotent); chạy lại sau khi bị dừng sẽ làm tiếp phần còn thiếu.

File PDF gốc chỉ lưu khi `--keep-pdf` (raw/news/pdf/{MÃ}/{news_id}.pdf): 3 năm gần ~23k file × ~1,9 MB ≈ 44 GB.
Tải song song bằng luồng (giới hạn tốc độ theo máy chủ), OCR bằng tiến trình con (mặc định 4).
"""

from __future__ import annotations

import argparse
import logging
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Executor, Future, ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import pandas as pd

from core import calendar, paths
from core.calendar import TZ
from core.storage import Storage, get_storage
from pipelines.cleaning import pdf_extractor as X
from sources.pdf import PdfClient, PdfFetchError

log = logging.getLogger(__name__)

SKIP_TYPES = frozenset({"earnings", "dividend_cash", "dividend_stock"})
YEARS_BACK = 3
MAX_ATTEMPTS = 3
DOWNLOAD_WORKERS = 4  # ARCHITECTURE §5: tối đa 4 luồng tới nguồn
OCR_WORKERS = 4
CHUNK = 100  # ghi kết quả sau mỗi chừng này tin — dừng giữa chừng chỉ mất phần đang làm
FINAL = frozenset({"ok", "not_found", "http_error", "not_pdf", "too_large", "bad_pdf"})
RETRY = frozenset({"fetch_error", "extract_error"})

COLUMNS = [
    "news_id",
    "ticker",
    "pdf_url",
    "status",
    "error",
    "attempts",
    "pdf_sha256",
    "pdf_bytes",
    "pages_total",
    "pages_read",
    "ocr_pages",
    "content_source",
    "extract_quality",
    "text",
    "engine",
    "processed_at",
]
_DTYPES = {
    "attempts": "int64",
    "pdf_bytes": "Int64",
    "pages_total": "Int64",
    "pages_read": "Int64",
    "ocr_pages": "Int64",
    "extract_quality": "float64",
    "processed_at": f"datetime64[ns, {TZ.key}]",
}


def empty() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype=_DTYPES.get(c, "object")) for c in COLUMNS})


def _typed(df: pd.DataFrame) -> pd.DataFrame:
    for c in COLUMNS:
        if c not in df:
            df[c] = None
    return df[COLUMNS].astype(_DTYPES)


def load(ticker: str, storage: Storage | None = None) -> pd.DataFrame:
    storage = storage or get_storage()
    key = paths.news_pdf_processed(ticker)
    return _typed(storage.read_parquet(key)) if storage.exists(key) else empty()


# ---------------------------------------------------------------- chọn tin


def candidates(news: pd.DataFrame, since: date, skip_types: Iterable[str] = SKIP_TYPES) -> pd.DataFrame:
    """Tin quan trọng có PDF, công bố từ `since`, trừ các loại trong `skip_types`."""
    if news.empty:
        return news.iloc[0:0]
    skip = set(skip_types)
    since_ts = pd.Timestamp(since, tz=TZ)
    m = (
        news["news_group"].eq("important")
        & news["pdf_url"].notna()
        & news["pdf_url"].astype(str).str.strip().ne("")
        & (news["published_at"] >= since_ts)
        & ~news["news_type"].isin(skip)
    )
    return news.loc[m]


def wants_pdf(row: Mapping, since: date | None = None, skip_types: Iterable[str] = SKIP_TYPES) -> bool:
    """Bản một-tin của `candidates` (dùng trong phiên): tin quan trọng có PDF, không thuộc `skip_types`."""
    url = row.get("pdf_url")
    if row.get("news_group") != "important" or not isinstance(url, str) or not url.strip():
        return False
    if row.get("news_type") in set(skip_types):
        return False
    if since is not None:
        ts = row.get("published_at")
        return ts is not None and not pd.isna(ts) and pd.Timestamp(ts) >= pd.Timestamp(since, tz=TZ)
    return True


def pending(cands: pd.DataFrame, done: pd.DataFrame) -> pd.DataFrame:
    """Bỏ tin đã có kết quả cuối, hoặc đã thử lỗi tạm thời đủ MAX_ATTEMPTS lần."""
    if done.empty or cands.empty:
        return cands
    finished = done.loc[done["status"].isin(FINAL) | (done["attempts"] >= MAX_ATTEMPTS), "news_id"]
    return cands.loc[~cands["news_id"].isin(set(finished))]


# ---------------------------------------------------------------- xử lý một tin


def _extract_job(data: bytes, max_pages: int, engine: X.OcrEngine | None = None) -> dict:
    """Chạy trong tiến trình con (hoặc tại chỗ khi workers=0). Trả về dict để truyền qua tiến trình gọn."""
    try:
        r = X.extract(data, max_pages=max_pages, engine=engine)
    except X.PdfError as e:
        return {"status": "bad_pdf", "error": str(e)}
    except Exception as e:  # Tesseract thiếu/lỗi... — thử lại lần sau
        return {"status": "extract_error", "error": f"{type(e).__name__}: {e}"}
    return {
        "status": "ok",
        "pdf_sha256": r.pdf_sha256,
        "pages_total": r.pages_total,
        "pages_read": len(r.pages),
        "ocr_pages": sum(p.source == "ocr" for p in r.pages),
        "content_source": r.content_source,
        "extract_quality": r.extract_quality,
        "text": r.text,
        "engine": r.engine,
    }


def _download(row: dict, client: PdfClient, storage: Storage, keep_pdf: bool) -> tuple[bytes | None, dict]:
    """(bytes PDF hoặc None, các trường kết quả đã biết)."""
    base = {"news_id": row["news_id"], "ticker": row["ticker"], "pdf_url": row["pdf_url"]}
    try:
        data = client.fetch(row["pdf_url"])
    except PdfFetchError as e:
        return None, {**base, "status": e.kind, "error": str(e)}
    except Exception as e:  # lỗi bất ngờ của thư viện HTTP: coi như lỗi tạm thời
        return None, {**base, "status": "fetch_error", "error": f"{type(e).__name__}: {e}"}
    if keep_pdf:
        storage.write_bytes(paths.news_pdf(row["ticker"], row["news_id"]), data)
    return data, {**base, "pdf_bytes": len(data)}


def process_one(
    row: dict,
    *,
    client: PdfClient,
    engine: X.OcrEngine | None = None,
    storage: Storage | None = None,
    keep_pdf: bool = False,
    max_pages: int = X.MAX_PAGES,
    now: datetime | None = None,
) -> dict:
    """Tải + trích một tin, đồng bộ — dùng trong phiên (GĐ 6). `row` cần news_id, ticker, pdf_url."""
    storage = storage or get_storage()
    data, rec = _download(row, client, storage, keep_pdf)
    if data is not None:
        rec |= _extract_job(data, max_pages, engine)
    rec["processed_at"] = calendar.to_vn(now) if now else calendar.now()
    return rec


# ---------------------------------------------------------------- chạy hàng loạt


@dataclass
class PdfReport:
    tickers: int = 0
    candidates: int = 0
    todo: int = 0
    statuses: Counter = field(default_factory=Counter)
    pages: int = 0
    ocr_pages: int = 0
    seconds: float = 0.0

    def summary(self) -> str:
        done = sum(self.statuses.values())
        rate = f", {self.seconds / self.pages:.2f} s/trang" if self.pages else ""
        st = ", ".join(f"{k} {v}" for k, v in self.statuses.most_common())
        return (
            f"{self.tickers} mã, {self.candidates:,} tin đủ điều kiện, cần làm {self.todo:,}, đã xử lý {done:,}"
            f" ({st or 'không có'}) | {self.pages:,} trang ({self.ocr_pages:,} OCR) trong {self.seconds:.0f}s{rate}"
        )


class _Inline(Executor):
    """Chạy ngay trong tiến trình hiện tại — cho test, và khi chỉ có vài tin."""

    def submit(self, fn: Callable, /, *args, **kwargs) -> Future:
        f: Future = Future()
        try:
            f.set_result(fn(*args, **kwargs))
        except BaseException as e:
            f.set_exception(e)
        return f


def _news_tickers(storage: Storage) -> list[str]:
    prefix = paths.news_processed("AAA").rsplit("/", 1)[0] + "/"
    return sorted(k.rsplit("/", 1)[1].removesuffix(".parquet") for k in storage.list(prefix))


def run(
    tickers: Iterable[str] | None = None,
    *,
    since: date | None = None,
    limit: int | None = None,
    workers: int = OCR_WORKERS,
    keep_pdf: bool = False,
    skip_types: Iterable[str] = SKIP_TYPES,
    max_pages: int = X.MAX_PAGES,
    storage: Storage | None = None,
    client: PdfClient | None = None,
    engine: X.OcrEngine | None = None,
    now: datetime | None = None,
) -> PdfReport:
    """Xử lý tin chưa có kết quả, mới nhất trước. `workers=0`: OCR tại chỗ (dùng được `engine` tuỳ chọn)."""
    storage = storage or get_storage()
    fixed_now = calendar.to_vn(now) if now else None  # test cố định giờ; chạy thật thì lấy giờ lúc xong từng tin
    since = since or ((fixed_now or calendar.now()).date() - timedelta(days=365 * YEARS_BACK))
    tickers = [t.upper() for t in tickers] if tickers else _news_tickers(storage)
    rep = PdfReport(tickers=len(tickers))

    def prepare(t: str) -> tuple[str, pd.DataFrame, pd.DataFrame]:
        key = paths.news_processed(t)
        news = storage.read_parquet(key) if storage.exists(key) else pd.DataFrame()
        cands = candidates(news, since, skip_types)
        return t, cands, load(t, storage)

    with ThreadPoolExecutor(16) as pool:
        prepared = list(pool.map(prepare, tickers))
    tables = {t: done for t, _, done in prepared}
    rep.candidates = sum(len(c) for _, c, _ in prepared)
    todo = pd.concat([pending(c, tables[t]) for t, c, _ in prepared if not c.empty] or [pd.DataFrame()])
    if todo.empty:
        log.info("Không có PDF nào cần xử lý — %s", rep.summary())
        return rep
    todo = todo.sort_values("published_at", ascending=False)
    if limit:
        todo = todo.head(limit)
    rep.todo = len(todo)
    log.info(
        "Xử lý %d PDF (%d mã, từ %s)%s", rep.todo, todo["ticker"].nunique(), since, ", lưu PDF gốc" if keep_pdf else ""
    )

    own_client = client is None
    client = client or PdfClient()
    t0 = time.perf_counter()
    ocr_pool: Executor = ProcessPoolExecutor(workers, initializer=X.configure_worker) if workers > 0 else _Inline()
    rows = todo[["news_id", "ticker", "pdf_url"]].to_dict("records")
    try:
        with ThreadPoolExecutor(DOWNLOAD_WORKERS) as dl:
            for start in range(0, len(rows), CHUNK):
                chunk = rows[start : start + CHUNK]
                downloads = [dl.submit(_download, r, client, storage, keep_pdf) for r in chunk]
                jobs: list[tuple[dict, Future | None]] = []
                for d in downloads:
                    data, rec = d.result()
                    job = None
                    if data is not None:
                        job = ocr_pool.submit(_extract_job, data, max_pages, engine if workers == 0 else None)
                    jobs.append((rec, job))
                results = []
                for rec, job in jobs:
                    if job is not None:
                        rec |= job.result()
                    rec["processed_at"] = fixed_now or calendar.now()
                    results.append(rec)
                save_results(results, storage, tables)
                for r in results:
                    rep.statuses[r["status"]] += 1
                    rep.pages += int(r.get("pages_read") or 0)
                    rep.ocr_pages += int(r.get("ocr_pages") or 0)
                rep.seconds = time.perf_counter() - t0
                log.info("Đã xử lý %d/%d — %s", min(start + CHUNK, len(rows)), len(rows), rep.summary())
    finally:
        ocr_pool.shutdown(wait=True, cancel_futures=True)
        if own_client:
            client.close()
    return rep


def save_results(results: list[dict], storage: Storage, tables: dict[str, pd.DataFrame] | None = None) -> None:
    """Gộp kết quả mới vào bảng từng mã (cộng dồn số lần thử) rồi ghi lại.

    `tables`: bảng đã đọc sẵn theo mã (chạy hàng loạt); thiếu mã nào thì đọc từ storage. Được cập nhật tại chỗ.
    """
    if not results:
        return
    tables = {} if tables is None else tables
    new = pd.DataFrame(results)
    for t, part in new.groupby("ticker", sort=False):
        if t not in tables:
            tables[t] = load(t, storage)
        old = tables[t]
        prev = old.set_index("news_id")["attempts"] if not old.empty else pd.Series(dtype="int64")
        part = part.copy()
        part["attempts"] = part["news_id"].map(prev).fillna(0).astype("int64") + 1
        merged = pd.concat([old[~old["news_id"].isin(part["news_id"])], _typed(part)], ignore_index=True)
        tables[t] = _typed(merged)
        storage.write_parquet(paths.news_pdf_processed(t), tables[t])


def stats(storage: Storage | None = None) -> pd.DataFrame:
    """Số tin theo trạng thái và nguồn nội dung, cho mọi mã đã xử lý."""
    storage = storage or get_storage()
    prefix = paths.news_pdf_processed("AAA").rsplit("/", 1)[0] + "/"
    keys = sorted(storage.list(prefix))
    with ThreadPoolExecutor(16) as pool:
        parts = list(pool.map(lambda k: storage.read_parquet(k, columns=["status", "content_source"]), keys))
    if not parts:
        return pd.DataFrame(columns=["status", "content_source", "n"])
    df = pd.concat(parts, ignore_index=True)
    return df.value_counts(["status", "content_source"], dropna=False).rename("n").reset_index()


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="Tải + trích PDF cho tin chưa xử lý")
    r.add_argument("--ticker", nargs="*")
    r.add_argument("--since", type=date.fromisoformat, help=f"Mặc định: {YEARS_BACK} năm gần nhất")
    r.add_argument("--limit", type=int, help="Xử lý tối đa N tin (mới nhất trước)")
    r.add_argument("--workers", type=int, default=OCR_WORKERS, help="Số tiến trình OCR (0 = chạy tại chỗ)")
    r.add_argument("--keep-pdf", action="store_true", help="Lưu file PDF gốc vào raw/news/pdf")
    r.add_argument("--all-types", action="store_true", help="Không bỏ KQKD và cổ tức")
    sub.add_parser("stats", help="Thống kê kết quả đã có")
    args = ap.parse_args(argv)

    setup_logging(to_file=False)
    if args.cmd == "stats":
        log.info("Kết quả PDF:\n%s", stats().to_string(index=False))
        return
    rep = run(
        args.ticker,
        since=args.since,
        limit=args.limit,
        workers=args.workers,
        keep_pdf=args.keep_pdf,
        skip_types=() if args.all_types else SKIP_TYPES,
    )
    log.info("Xong: %s", rep.summary())


if __name__ == "__main__":
    main()
