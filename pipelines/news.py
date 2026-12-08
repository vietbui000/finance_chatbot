"""Pipeline tin doanh nghiệp (ARCHITECTURE §4.1, PROJECT_PLAN GĐ1).

    python -m pipelines.news import-legacy             # nhập tin cũ từ bucket chung (raw/ssi, 2019 → 05/2026)
    python -m pipelines.news update --group HOSE HNX UPCOM   # tải tin mới từ SSI (từ tin cuối đã có − 7 ngày)
    python -m pipelines.news update --ticker FPT --since 2026-01-01
    python -m pipelines.news classify                  # phân loại lại mọi tin (sau khi sửa config/news_types.yaml)

Kết quả: processed/news/{MÃ}.parquet — mỗi dòng một tin:
    news_id, ticker, title, content (chữ thuần từ HTML), source (HOSE/HNX/CafeF…), source_code,
    category, published_at (giờ VN), updated_at, url (trang gốc), pdf_url (file đính kèm đầu tiên),
    pdf_urls (mọi file đính kèm), content_source (ssi | ssi_legacy), received_at,
    news_type, news_group (phân loại sơ bộ theo tiêu đề — pipelines/news_types.py)
Bản gốc: raw/news/ssi/{MÃ}/{ngày tải}.json (tải mới) · raw/news/ssi_legacy/{MÃ}/archive.parquet (nhập cũ).

Khử trùng: theo news_id, rồi theo (mã, tiêu đề chuẩn hoá, giờ công bố) — giữ bản cập nhật sau cùng.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import re
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import pandas as pd

from core import calendar, paths
from core.calendar import TZ
from core.storage import Storage, get_storage
from pipelines import news_types
from sources.ssi_news import SsiNewsClient

log = logging.getLogger(__name__)

NEWS_START = date(2019, 1, 1)  # SSI không có tin trước 2019 đáng kể
OVERLAP_DAYS = 7  # tải lại 7 ngày gần nhất để bắt tin được sửa / đăng muộn
IO_WORKERS = 16
LEGACY_PREFIX = "raw/ssi/"  # trong bucket chung (ngoài MINIO_PREFIX), chỉ đọc
COLUMNS = [
    "news_id",
    "ticker",
    "title",
    "content",
    "source",
    "source_code",
    "category",
    "published_at",
    "updated_at",
    "url",
    "pdf_url",
    "pdf_urls",
    "content_source",
    "received_at",
    "news_type",
    "news_group",
]

_TS_DTYPE = f"datetime64[ns, {TZ.key}]"
_TAG_BREAK = re.compile(r"(?i)<\s*(br|/p|/div|/tr|/li|/h\d)\b[^>]*>")
_TAG_CELL = re.compile(r"(?i)<\s*/t[dh]\s*>")
_TAG = re.compile(r"<[^>]+>")
_PDF = re.compile(r"""(?i)href\s*=\s*["']([^"']+?\.pdf)(?:[?#][^"']*)?["']""")
_SPACES = re.compile(r"[ \t ]+")
_BLANKS = re.compile(r"\n\s*\n+")


def html_to_text(s: str | None) -> str:
    """HTML → chữ thuần: giữ xuống dòng theo đoạn/hàng bảng, bỏ thẻ, gộp khoảng trắng."""
    if not s:
        return ""
    s = _TAG_BREAK.sub("\n", s)
    s = _TAG_CELL.sub(" | ", s)
    s = html.unescape(_TAG.sub(" ", s)).replace("\r", "")
    s = _SPACES.sub(" ", s)
    s = "\n".join(line.strip(" |") for line in s.split("\n"))
    return _BLANKS.sub("\n\n", s).strip()


def pdf_links(s: str | None) -> list[str]:
    if not s:
        return []
    return list(dict.fromkeys(m.strip() for m in _PDF.findall(s)))


def _clean_title(s: str | None) -> str:
    return _SPACES.sub(" ", html.unescape(s or "")).strip()


def _ts(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, format="%d/%m/%Y %H:%M:%S", errors="coerce").dt.tz_localize(TZ)


def normalize(items: list[dict], ticker: str, content_source: str, received_at: datetime | None) -> pd.DataFrame:
    """Danh sách tin thô của SSI → bảng chuẩn (chưa khử trùng)."""
    if not items:
        return empty()
    raw = pd.DataFrame(items)
    full = raw.get("fullContent", pd.Series([None] * len(raw)))
    short = raw.get("shortContent", pd.Series([None] * len(raw)))
    body = [f if isinstance(f, str) and f.strip() else (s or "") for f, s in zip(full, short, strict=True)]
    pdfs = [pdf_links(b) for b in body]
    sym = raw.get("symbol", pd.Series([ticker] * len(raw))).fillna(ticker).astype(str).str.upper()
    df = pd.DataFrame(
        {
            "news_id": raw["newId"].astype(str),
            "ticker": sym,
            "title": raw.get("title", pd.Series([""] * len(raw))).map(_clean_title),
            "content": [html_to_text(b) for b in body],
            "source": raw.get("newsSource"),
            "source_code": raw.get("sourceCode"),
            "category": raw.get("categoryCode"),
            "published_at": _ts(raw.get("publicDate")),
            "updated_at": _ts(raw.get("updateDate", raw.get("publicDate"))),
            "url": raw.get("newsSourceLink"),
            "pdf_url": [p[0] if p else None for p in pdfs],
            "pdf_urls": pdfs,
            "content_source": content_source,
            "received_at": pd.Series(
                [calendar.to_vn(received_at) if received_at else pd.NaT] * len(raw), dtype=_TS_DTYPE
            ),
        }
    )
    df = news_types.annotate(df[df["published_at"].notna()])
    return df[COLUMNS].reset_index(drop=True)


def empty() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype="object") for c in COLUMNS}).astype(
        {c: _TS_DTYPE for c in ("published_at", "updated_at", "received_at")}
    )


def dedup(df: pd.DataFrame) -> pd.DataFrame:
    """Bỏ tin trùng: cùng news_id, hoặc cùng (mã, tiêu đề chuẩn hoá, giờ công bố). Giữ bản cập nhật sau cùng."""
    if df.empty:
        return df
    df = df.sort_values(["updated_at", "received_at"], na_position="first", kind="stable")
    df = df.drop_duplicates("news_id", keep="last")
    key = df["title"].str.lower().str.replace(r"\W+", " ", regex=True).str.strip()
    df = df.loc[~pd.DataFrame({"t": df["ticker"], "k": key, "p": df["published_at"]}).duplicated(keep="last")]
    return df.sort_values(["published_at", "news_id"]).reset_index(drop=True)


def merge(old: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """Gộp + khử trùng; phân loại lại toàn bộ (tin cũ có thể chưa có cột loại, hoặc từ khoá đã đổi)."""
    parts = [d for d in (old, new) if not d.empty]
    if not parts:
        return empty()
    return news_types.annotate(dedup(pd.concat(parts, ignore_index=True)))[COLUMNS]


def _load(storage: Storage, ticker: str) -> pd.DataFrame:
    key = paths.news_processed(ticker)
    return storage.read_parquet(key) if storage.exists(key) else empty()


@dataclass
class NewsReport:
    tickers: int = 0
    fetched: int = 0  # số tin thô nhận được
    added: dict[str, int] = field(default_factory=dict)  # mã → số tin mới sau khử trùng
    failed: dict[str, str] = field(default_factory=dict)

    def summary(self) -> str:
        return (
            f"{self.tickers} mã, nhận {self.fetched:,} tin, thêm {sum(self.added.values()):,} tin mới, "
            f"lỗi {len(self.failed)} mã"
        )


# ---------- tin cũ trong bucket chung ----------
def legacy_files(src: Storage) -> dict[str, str]:
    """{MÃ: key} các file raw/ssi/{MÃ}/{MÃ}_historical.json."""
    out = {}
    for k in src.list(LEGACY_PREFIX):
        parts = k.split("/")
        if len(parts) == 4 and parts[3].endswith(".json"):
            out[parts[2].upper()] = k
    return out


def import_legacy(src: Storage, dst: Storage, tickers: Iterable[str] | None = None) -> NewsReport:
    files = legacy_files(src)
    if tickers is not None:
        want = {t.upper() for t in tickers}
        files = {t: k for t, k in files.items() if t in want}
    rep = NewsReport(tickers=len(files))

    def one(item: tuple[str, str]) -> tuple[str, int, int, str | None]:
        t, key = item
        try:
            items = json.loads(src.read_bytes(key))
            # Lưu bản gốc nén (mọi trường dạng chữ) vào kho của bot — bucket chung có thể bị người khác dọn.
            dst.write_parquet(paths.news_raw_archive("ssi_legacy", t), pd.DataFrame(items).astype("string"))
            new = normalize(items, t, "ssi_legacy", None)
            old = _load(dst, t)
            merged = merge(old, new)
            dst.write_parquet(paths.news_processed(t), merged)
            return t, len(items), len(merged) - len(old), None
        except Exception as e:  # một mã lỗi không làm dừng cả đợt
            return t, 0, 0, f"{type(e).__name__}: {e}"

    with ThreadPoolExecutor(IO_WORKERS) as pool:
        for i, (t, n, added, err) in enumerate(pool.map(one, sorted(files.items())), 1):
            if err:
                rep.failed[t] = err
                log.warning("%s: %s", t, err)
            else:
                rep.fetched += n
                rep.added[t] = added
            if i % 200 == 0:
                log.info("Đã nhập %d/%d mã", i, len(files))
    return rep


# ---------- tải mới từ SSI ----------
def update(
    tickers: Iterable[str],
    *,
    since: date | None = None,
    client: SsiNewsClient | None = None,
    storage: Storage | None = None,
    now: datetime | None = None,
) -> NewsReport:
    """Tải tin mới cho từng mã: từ `since`, hoặc từ tin cuối đã có − 7 ngày, hoặc từ 2019."""
    storage = storage or get_storage()
    own = client is None
    client = client or SsiNewsClient()
    now = calendar.to_vn(now) if now else calendar.now()
    tickers = list(dict.fromkeys(t.upper() for t in tickers))
    rep = NewsReport(tickers=len(tickers))
    try:
        with ThreadPoolExecutor(IO_WORKERS) as pool:
            existing = dict(zip(tickers, pool.map(lambda t: _load(storage, t), tickers), strict=True))
            writes = []
            for i, t in enumerate(tickers, 1):
                old = existing[t]
                start = since or (
                    old["published_at"].max().date() - timedelta(days=OVERLAP_DAYS) if not old.empty else NEWS_START
                )
                try:
                    items = client.company_news(t, start, now.date())
                except Exception as e:
                    rep.failed[t] = f"{type(e).__name__}: {e}"
                    log.warning("%s: %s", t, rep.failed[t])
                    continue
                rep.fetched += len(items)
                new = normalize(items, t, "ssi", now)
                merged = merge(old, new)
                rep.added[t] = len(merged) - len(old)
                if items:  # ghi song song, không chờ — API mới là phần chậm
                    writes.append(pool.submit(storage.write_json, paths.news_raw("ssi", t, now.date()), items))
                if rep.added[t]:
                    writes.append(pool.submit(storage.write_parquet, paths.news_processed(t), merged))
                if i % 100 == 0:
                    log.info("Đã tải %d/%d mã — %s", i, len(tickers), rep.summary())
            for w in writes:
                w.result()
    finally:
        if own:
            client.close()
    return rep


# ---------- phân loại lại ----------
def reclassify(tickers: Iterable[str] | None = None, storage: Storage | None = None) -> pd.Series:
    """Phân loại lại tin đã lưu theo config/news_types.yaml hiện tại. Trả về số tin theo loại."""
    storage = storage or get_storage()
    prefix = paths.news_processed("AAA").rsplit("/", 1)[0] + "/"
    keys = [paths.news_processed(t) for t in tickers] if tickers else sorted(storage.list(prefix))

    def one(key: str) -> pd.Series:
        df = news_types.annotate(storage.read_parquet(key))
        storage.write_parquet(key, df[COLUMNS])
        return df["news_type"].value_counts()

    with ThreadPoolExecutor(IO_WORKERS) as pool:
        counts = list(pool.map(one, keys))
    log.info("Đã phân loại lại %d mã", len(keys))
    return pd.concat(counts).groupby(level=0).sum().sort_values(ascending=False) if counts else pd.Series(dtype=int)


def main(argv: list[str] | None = None) -> None:
    from core.config import get_settings
    from core.log import setup_logging
    from core.storage import MinioStorage, minio_client
    from pipelines.prices import resolve_tickers
    from sources.vci import VciClient

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    imp = sub.add_parser("import-legacy", help="Nhập tin cũ từ bucket chung (chỉ đọc)")
    imp.add_argument("--ticker", nargs="*")
    upd = sub.add_parser("update", help="Tải tin mới từ SSI")
    upd.add_argument("--group", nargs="*", help="HOSE HNX UPCOM VN30 …")
    upd.add_argument("--ticker", nargs="*")
    upd.add_argument("--since", type=date.fromisoformat, help="Tải từ ngày này (YYYY-MM-DD)")
    cls = sub.add_parser("classify", help="Phân loại lại tin đã lưu (sau khi sửa config/news_types.yaml)")
    cls.add_argument("--ticker", nargs="*")
    args = ap.parse_args(argv)

    setup_logging(to_file=False)
    if args.cmd == "classify":
        counts = reclassify(args.ticker)
        log.info("Số tin theo loại:\n%s", counts.to_string())
        return
    if args.cmd == "import-legacy":
        s = get_settings()
        if not (s.minio_configured and s.minio_bucket):
            raise SystemExit("Cần cấu hình MinIO trong .env")
        src = MinioStorage(minio_client(s), s.minio_bucket, "")  # gốc bucket chung, chỉ đọc
        rep = import_legacy(src, get_storage(), args.ticker)
    else:
        with VciClient() as vci:
            tickers = resolve_tickers(args.group, args.ticker, vci)
        log.info("Tải tin %d mã%s", len(tickers), f" từ {args.since}" if args.since else "")
        rep = update(tickers, since=args.since)
    log.info("Xong: %s", rep.summary())
    if rep.failed:
        log.warning("Lỗi: %s", ", ".join(sorted(rep.failed)))


if __name__ == "__main__":
    main()
