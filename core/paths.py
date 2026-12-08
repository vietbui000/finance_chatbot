"""Quy ước đường dẫn dữ liệu (ARCHITECTURE §4.1).

Mọi đường dẫn file dữ liệu đều sinh từ đây — không viết chuỗi cứng ở nơi khác.
Đường dẫn là key tương đối, dùng chung cho backend local và MinIO.
"""

from __future__ import annotations

import re
from datetime import date

_TICKER_RE = re.compile(r"^[A-Z0-9]{3,10}$")
_SAFE_RE = re.compile(r"^[A-Za-z0-9_.\-]+$")


def _ticker(t: str) -> str:
    t = t.strip().upper()
    if not _TICKER_RE.match(t):
        raise ValueError(f"Mã không hợp lệ: {t!r}")
    return t


def _safe(part: str) -> str:
    if not _SAFE_RE.match(part) or part in {".", ".."}:
        raise ValueError(f"Thành phần đường dẫn không hợp lệ: {part!r}")
    return part


def _d(d: date | str) -> str:
    return d.isoformat() if isinstance(d, date) else date.fromisoformat(d).isoformat()


# ---------- raw (bất biến) ----------
def price_raw(ticker: str, d: date | str) -> str:
    return f"raw/prices/{_ticker(ticker)}/{_d(d)}.parquet"


def index_raw(index: str, d: date | str) -> str:
    return f"raw/indices/{_safe(index.upper())}/{_d(d)}.parquet"


def intraday_raw(d: date | str) -> str:
    return f"raw/intraday/{_d(d)}/bars_1m.parquet"


def news_raw(source: str, ticker: str, d: date | str) -> str:
    return f"raw/news/{_safe(source)}/{_ticker(ticker)}/{_d(d)}.json"


def disclosure_raw(exchange: str, d: date | str) -> str:
    return f"raw/news/disclosure/{_safe(exchange.upper())}/{_d(d)}.json"


def news_raw_archive(source: str, ticker: str) -> str:
    """Bản gốc của một đợt nhập lớn (vd. tin cũ), nén thành một file mỗi mã."""
    return f"raw/news/{_safe(source)}/{_ticker(ticker)}/archive.parquet"


def news_pdf(ticker: str, news_id: str) -> str:
    return f"raw/news/pdf/{_ticker(ticker)}/{_safe(str(news_id))}.pdf"


def financials_raw(ticker: str, d: date | str) -> str:
    """Phản hồi gốc của nguồn (mọi báo cáo của một mã), chỉ ghi khi nội dung đổi."""
    return f"raw/financials/{_ticker(ticker)}/{_d(d)}.json.gz"


def corporate_actions_raw(ticker: str, d: date | str) -> str:
    """Phản hồi gốc (danh sách sự kiện + chi tiết đợt quyền mua), chỉ ghi khi nội dung đổi."""
    return f"raw/corporate_actions/{_ticker(ticker)}/{_d(d)}.json.gz"


# ---------- processed ----------
def price_processed(ticker: str) -> str:
    return f"processed/prices/{_ticker(ticker)}.parquet"


def price_unadjusted(ticker: str) -> str:
    """Giá gốc (chưa điều chỉnh) dựng lại từ giá điều chỉnh + sự kiện quyền, kèm cờ trần/sàn."""
    return f"processed/prices_unadjusted/{_ticker(ticker)}.parquet"


def index_processed(index: str) -> str:
    return f"processed/indices/{_safe(index.upper())}.parquet"


def foreign_flow(ticker: str) -> str:
    return f"processed/foreign_flow/{_ticker(ticker)}.parquet"


def corporate_actions(ticker: str) -> str:
    return f"processed/corporate_actions/{_ticker(ticker)}.parquet"


def news_processed(ticker: str) -> str:
    return f"processed/news/{_ticker(ticker)}.parquet"


def news_pdf_processed(ticker: str) -> str:
    """Nội dung PDF đính kèm đã trích (lớp chữ / OCR) — bảng riêng, nối với processed/news qua news_id."""
    return f"processed/news_pdf/{_ticker(ticker)}.parquet"


def news_events(ticker: str) -> str:
    return f"processed/news_events/{_ticker(ticker)}.parquet"


EVENT_STATS = "processed/event_stats.parquet"


def financials_processed(report: str, period: str, ticker: str) -> str:
    return f"processed/financials/{_safe(report)}/{_safe(period)}/{_ticker(ticker)}.parquet"


def financials_items(ticker: str) -> str:
    """Danh mục chỉ tiêu (tên Việt/Anh, cấp, chỉ tiêu cha) theo loại doanh nghiệp của mã."""
    return f"processed/financials/items/{_ticker(ticker)}.parquet"


def financials_state(ticker: str) -> str:
    """Lần tải gần nhất: mã băm nội dung, loại doanh nghiệp — để bỏ qua khi không có gì mới."""
    return f"processed/financials/state/{_ticker(ticker)}.json"


# ---------- danh mục ----------
SYMBOLS = "processed/reference/symbols.parquet"  # mọi cổ phiếu, kể cả đã huỷ niêm yết


PANEL_PRICES = "processed/panel/prices.parquet"  # giá mọi mã gộp một bảng dọc (ml/common/dataset.py)
PANEL_META = "processed/panel/prices.json"  # phiên bản panel — để bản sao trên máy biết khi nào tải lại


# ---------- features ----------
def features_daily(ticker: str) -> str:
    return f"features/daily/{_ticker(ticker)}.parquet"


FEATURES_MARKET = "features/market/daily.parquet"
FEATURES_TICKERS = "features/market/tickers.parquet"  # mỗi mã một dòng ở phiên gần nhất (features/market.py)
FEATURES_SECTORS = "features/market/sectors.parquet"
EVENTS_NEWS = "features/events/news_car.parquet"  # phản ứng giá quanh mỗi tin (ml/event/event_study.py)
EVENTS_STRUCTURED = "features/events/structured.parquet"  # sự kiện có độ lớn + phản ứng giá (ml/event/magnitude.py)
FEATURES_FUNDAMENTAL = "features/fundamental/tickers.parquet"  # lợi nhuận/vốn/cổ phiếu (features/fundamental.py)
FUNDAMENTAL_PIT = "features/fundamental/pit.parquet"  # BCTC quý theo ngày công bố (ml/research/fundamentals.py)


def factors(d: date | str) -> str:
    return f"features/factors/{_d(d)}.parquet"


# ---------- predictions, models, reports ----------
def predictions(model_name: str, d: date | str) -> str:
    return f"predictions/{_safe(model_name)}/{_d(d)}.parquet"


def model_dir(model_name: str, version: str) -> str:
    return f"models/{_safe(model_name)}/{_safe(version)}"


def model_latest(model_name: str) -> str:
    return f"models/{_safe(model_name)}/latest.json"


RESEARCH_LOG = "reports/research/log.parquet"  # nhật ký mọi lần chạy nghiên cứu/model (ml/common/research_log.py)


def research_report(factor: str, version: str) -> str:
    return f"reports/research/{_safe(factor)}/{_safe(version)}.md"


def data_quality_report(d: date | str, ext: str = "parquet") -> str:
    """Báo cáo chất lượng dữ liệu giá của một ngày chạy: `parquet` (mỗi mã một dòng) hoặc `md`."""
    return f"reports/data_quality/{_d(d)}.{_safe(ext)}"


def model_report(model_name: str, version: str) -> str:
    return f"reports/models/{_safe(model_name)}/{_safe(version)}.md"
