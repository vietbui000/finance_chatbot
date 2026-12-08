"""Độ tin cậy của tin: ✅ chính thức · 🟢 có tài liệu · ⚪ chưa xác minh (ARCHITECTURE §6.2).

Luật trong `config/trusted_sources.yaml`.

    assess(source="HOSE", url="https://www.hsx.vn/...", ticker="FPT")          # một tin — dùng lại trong phiên (GĐ 6)
    annotate(news_df, pdf_df, names)                                           # cả bảng tin của một mã
    python -m pipelines.credibility stats                                      # phân bố tier toàn thị trường
    python -m pipelines.credibility sample --out reports/credibility_sample.csv  # mẫu để chấm tay

Luật cố định, giải thích được (mỗi tin kèm một câu lý do), theo thứ tự:
1. Nguồn là kênh công bố chính thức **và** link bài gốc thuộc domain của kênh đó → `official`.
   Không cần chờ PDF: trang công bố nằm trên website của sở. Nhờ vậy trong phiên có ngay tier cuối cùng
   cho tin của sở, OCR xong chỉ bổ sung `doc_match`.
2. Có PDF đã đọc được (pipelines/news_pdf: status ok, có nội dung, chất lượng đủ) và nội dung nhắc tới mã CK
   hoặc tên công ty → `verified`.
3. Còn lại → `unverified` (báo chí không kèm tài liệu, tín hiệu SSI tự sinh, PDF chưa đọc / không đọc được).

`doc_match` (True/False/None = chưa có PDF đọc được) giữ riêng để soát PDF đính nhầm cả với tin chính thức.
Chưa làm: đối chiếu con số trong tin với BCTC (ARCHITECTURE §6.2) — để GĐ 8, khi trích con số từ nội dung.

Tier tính lúc đọc, không lưu bảng riêng: luật rẻ, và sửa config là có hiệu lực ngay không cần chạy lại.
"""

from __future__ import annotations

import argparse
import logging
import math
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd
import yaml

from core import paths
from core.config import ROOT_DIR
from core.storage import Storage, get_storage
from pipelines.news_types import fold

log = logging.getLogger(__name__)

CONFIG_FILE = ROOT_DIR / "config" / "trusted_sources.yaml"

OFFICIAL = "official"
VERIFIED = "verified"
UNVERIFIED = "unverified"
TIERS = (OFFICIAL, VERIFIED, UNVERIFIED)
BADGE = {OFFICIAL: "✅", VERIFIED: "🟢", UNVERIFIED: "⚪"}
LABEL = {OFFICIAL: "Chính thức", VERIFIED: "Có tài liệu", UNVERIFIED: "Chưa xác minh"}

READABLE = frozenset({"pdf_text", "pdf_ocr"})  # content_source có nội dung (khác pdf_empty)
PDF_COLUMNS = ["news_id", "status", "content_source", "extract_quality", "text"]


@dataclass(frozen=True)
class Config:
    channels: dict[str, tuple[str, ...]]  # tên nguồn (chữ hoa) → domain
    min_quality: float
    min_coverage: float
    generic_words: frozenset[str]


def parse(data: dict) -> Config:
    channels = {
        str(k).strip().upper(): tuple(d.strip().lower() for d in v) for k, v in (data["official_channels"]).items()
    }
    for name, domains in channels.items():
        if not domains:
            raise ValueError(f"Kênh {name!r} không có domain")
    nm = data.get("name_match") or {}
    return Config(
        channels=channels,
        min_quality=float(data.get("min_extract_quality", 0.5)),
        min_coverage=float(nm.get("min_coverage", 0.75)),
        generic_words=frozenset(fold(w) for w in nm.get("generic_words") or []),
    )


@lru_cache(maxsize=4)
def load(path: Path = CONFIG_FILE) -> Config:
    return parse(yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {})


def domain(url: str | None) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    host = urlparse(url.strip()).hostname
    return host.lower() if host else None


def _on(host: str | None, domains: Iterable[str]) -> bool:
    return host is not None and any(host == d or host.endswith("." + d) for d in domains)


def _blank(x) -> bool:
    return x is None or (isinstance(x, float) and math.isnan(x)) or (isinstance(x, str) and not x.strip())


def name_words(name: str | None, cfg: Config | None = None) -> tuple[str, ...]:
    """Từ đặc trưng của tên công ty: 'Công ty Cổ phần Chứng khoán Thành Công' → ('chung', 'khoan', 'thanh').

    Bỏ từ chung và từ một ký tự / toàn số. Tên chỉ còn một từ ngắn (< 4 ký tự) thì không dùng — dễ khớp nhầm.
    """
    cfg = cfg or load()
    words = tuple(w for w in fold(name).split() if w not in cfg.generic_words and len(w) > 1 and not w.isdigit())
    if len(words) == 1 and len(words[0]) < 4:
        return ()
    return words


def document_matches(text: str | None, ticker: str, names: Iterable[str] = (), cfg: Config | None = None) -> bool:
    """Nội dung có nhắc tới mã CK (nguyên từ) hoặc đủ từ đặc trưng của một trong các tên công ty."""
    cfg = cfg or load()
    folded = fold(text)
    if not folded:
        return False
    words = set(folded.split())
    if ticker.lower() in words:
        return True
    for n in names:
        w = name_words(n, cfg)
        if w and sum(x in words for x in w) / len(w) >= cfg.min_coverage:
            return True
    return False


@dataclass(frozen=True)
class Assessment:
    tier: str
    reason: str
    doc_match: bool | None  # None: chưa có PDF đọc được

    @property
    def badge(self) -> str:
        return BADGE[self.tier]


def assess(
    source: str | None,
    url: str | None,
    ticker: str,
    pdf: Mapping | None = None,
    names: Iterable[str] = (),
    *,
    has_pdf: bool | None = None,
    cfg: Config | None = None,
) -> Assessment:
    """Tier của một tin.

    `pdf`: dòng kết quả của pipelines/news_pdf (status, content_source, extract_quality, text) hoặc None.
    `has_pdf`: tin có link PDF không (chỉ để ghi lý do khi chưa có kết quả đọc PDF).
    """
    cfg = cfg or load()
    doc_match: bool | None = None
    doc_reason = "không có PDF" if has_pdf is False else "PDF chưa được đọc"
    if pdf is not None:
        status = pdf.get("status")
        quality = pdf.get("extract_quality")
        quality = None if _blank(quality) else float(quality)
        if status != "ok":
            doc_reason = f"PDF không đọc được ({status})"
        elif pdf.get("content_source") not in READABLE:
            doc_reason = "PDF không có nội dung chữ"
        elif quality is None or quality < cfg.min_quality:
            doc_reason = "PDF đọc được nhưng chất lượng thấp"
        else:
            doc_match = document_matches(pdf.get("text"), ticker, names, cfg)
            doc_reason = f"PDF nhắc tới {ticker}" if doc_match else f"nội dung PDF không nhắc tới {ticker}"

    src = "" if _blank(source) else str(source).strip()
    channel = cfg.channels.get(src.upper())
    host = domain(url)
    if channel is not None:
        if _on(host, channel):
            return Assessment(OFFICIAL, f"Đăng trên kênh công bố của {src} ({host})", doc_match)
        where = f"link thuộc {host}" if host else "không có link bài gốc"
        return Assessment(UNVERIFIED, f"Nguồn ghi {src} nhưng {where}", doc_match)
    if doc_match:
        return Assessment(VERIFIED, f"Nguồn {src or 'không rõ'}, {doc_reason}", doc_match)
    if not src:
        return Assessment(UNVERIFIED, "Tín hiệu tự sinh / không rõ nguồn", doc_match)
    return Assessment(UNVERIFIED, f"Nguồn {src}, {doc_reason}", doc_match)


def annotate(
    news: pd.DataFrame,
    pdf: pd.DataFrame | None = None,
    names: Mapping[str, Iterable[str]] | None = None,
    cfg: Config | None = None,
) -> pd.DataFrame:
    """Thêm cột tier, tier_reason, doc_match vào bảng tin (cột news_id, ticker, source, url, pdf_url).

    `pdf`: bảng processed/news_pdf (nối qua news_id); `names`: mã → các tên công ty (xem `company_names`).
    """
    cfg = cfg or load()
    out = news.copy()
    by_id: dict[str, dict] = {}
    if pdf is not None and not pdf.empty:
        by_id = {str(r["news_id"]): r for r in pdf.to_dict("records")}
    names = names or {}
    has_pdf = out["pdf_url"].map(lambda u: isinstance(u, str) and bool(u.strip())) if "pdf_url" in out else None
    res = [
        assess(
            r.get("source"),
            r.get("url"),
            str(r.get("ticker") or ""),
            by_id.get(str(r.get("news_id"))),
            names.get(str(r.get("ticker") or ""), ()),
            has_pdf=None if has_pdf is None else bool(has_pdf.iloc[i]),
            cfg=cfg,
        )
        for i, r in enumerate(out.to_dict("records"))
    ]
    out["tier"] = pd.Series([a.tier for a in res], index=out.index, dtype="object")
    out["tier_reason"] = pd.Series([a.reason for a in res], index=out.index, dtype="object")
    out["doc_match"] = pd.Series([a.doc_match for a in res], index=out.index, dtype="object")
    return out


def company_names(storage: Storage) -> dict[str, tuple[str, ...]]:
    """Mã → (tên đầy đủ, tên ngắn) từ processed/reference/symbols.parquet; chưa có file thì rỗng."""
    if not storage.exists(paths.SYMBOLS):
        return {}
    df = storage.read_parquet(paths.SYMBOLS, columns=["symbol", "name", "short_name"])
    return {
        str(r.symbol): tuple(n for n in (r.name, r.short_name) if isinstance(n, str) and n.strip())
        for r in df.itertuples()
    }


def read_pdf_results(ticker: str, storage: Storage) -> pd.DataFrame | None:
    key = paths.news_pdf_processed(ticker)
    return storage.read_parquet(key, columns=PDF_COLUMNS) if storage.exists(key) else None


# ---------- Toàn thị trường: thống kê và mẫu chấm tay ----------

NEWS_COLUMNS = ["news_id", "ticker", "title", "source", "url", "pdf_url", "published_at", "news_type", "news_group"]


def _tickers(storage: Storage) -> list[str]:
    prefix = paths.news_processed("AAA").rsplit("/", 1)[0] + "/"
    return sorted(k.rsplit("/", 1)[1].removesuffix(".parquet") for k in storage.list(prefix))


def annotate_all(tickers: Iterable[str] | None = None, storage: Storage | None = None) -> pd.DataFrame:
    storage = storage or get_storage()
    names = company_names(storage)
    tickers = list(tickers) if tickers else _tickers(storage)

    def one(t: str) -> pd.DataFrame:
        news = storage.read_parquet(paths.news_processed(t), columns=NEWS_COLUMNS)
        pdf = read_pdf_results(t, storage)
        out = annotate(news, pdf, names)
        text = pdf.set_index("news_id")["text"] if pdf is not None and not pdf.empty else pd.Series(dtype="object")
        out["pdf_text_head"] = out["news_id"].map(text).fillna("").str[:300].str.replace(r"\s+", " ", regex=True)
        return out

    with ThreadPoolExecutor(16) as pool:
        parts = list(pool.map(one, tickers))
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def summarize(df: pd.DataFrame) -> str:
    n = len(df)
    lines = [f"{n:,} tin, {df['ticker'].nunique():,} mã"]
    for t in TIERS:
        k = int((df["tier"] == t).sum())
        lines.append(f"  {BADGE[t]} {t:<10} {k:>9,} ({k / max(n, 1):.1%})")
    real = df[df["news_group"] != "auto"]
    lines.append(
        f"Bỏ tín hiệu tự sinh ({n - len(real):,}): " + ", ".join(f"{t} {(real['tier'] == t).mean():.1%}" for t in TIERS)
    )
    dm = df["doc_match"].dropna()
    if len(dm):
        lines.append(f"PDF đọc được: {len(dm):,}, khớp mã/tên công ty {dm.astype(bool).mean():.1%}")
        by_tier = df[df["doc_match"].notna()].groupby("tier")["doc_match"].apply(lambda s: s.astype(bool).mean())
        lines.append("  theo tier: " + ", ".join(f"{k} {v:.1%}" for k, v in by_tier.items()))
    lines.append("Lý do phổ biến nhất:")
    for reason, k in df["tier_reason"].str.replace(r"\(.*?\)", "(…)", regex=True).value_counts().head(12).items():
        lines.append(f"  {k:>9,}  {reason}")
    return "\n".join(lines)


def sample(df: pd.DataFrame, n: int = 100, seed: int = 7) -> pd.DataFrame:
    """Mẫu chấm tay ~`n` tin (bỏ tín hiệu tự sinh), chia đều cho các tier đang có tin.

    Trong mỗi tier, một nửa lấy từ tin có PDF đã đọc được (để soát cả `doc_match`).
    """
    real = df[df["news_group"] != "auto"]
    present = [t for t in TIERS if (real["tier"] == t).any()]
    per_tier = n // max(len(present), 1)
    parts = []
    for t in present:
        g = real[real["tier"] == t]
        with_doc = g[g["doc_match"].notna()]
        a = with_doc.sample(min(len(with_doc), per_tier // 2), random_state=seed)
        rest = g.drop(a.index)
        b = rest.sample(min(len(rest), per_tier - len(a)), random_state=seed)
        parts += [a, b]
    out = pd.concat(parts).sort_values(["tier", "published_at"], ascending=[True, False])
    cols = [
        "tier",
        "tier_reason",
        "doc_match",
        "ticker",
        "published_at",
        "source",
        "title",
        "url",
        "pdf_url",
        "pdf_text_head",
    ]
    out = out[cols].copy()
    out["published_at"] = out["published_at"].astype(str)
    out["dung_tier"] = ""  # cột để chấm tay: 1 = đúng, 0 = sai
    out["ghi_chu"] = ""
    return out


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stats", help="Phân bố tier")
    s.add_argument("--ticker", nargs="*")
    m = sub.add_parser("sample", help="Xuất mẫu chấm tay ra CSV")
    m.add_argument("--ticker", nargs="*")
    m.add_argument("-n", type=int, default=100, help="Số tin trong mẫu")
    m.add_argument("--seed", type=int, default=7)
    m.add_argument("--out", default="reports/credibility_sample.csv")
    args = ap.parse_args(argv)

    setup_logging(to_file=False)
    df = annotate_all(args.ticker)
    log.info("Độ tin cậy:\n%s", summarize(df))
    if args.cmd == "sample":
        out = sample(df, args.n, args.seed)
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        out.to_csv(args.out, index=False, encoding="utf-8-sig")
        log.info("Đã ghi %d tin vào %s", len(out), args.out)


if __name__ == "__main__":
    main()
