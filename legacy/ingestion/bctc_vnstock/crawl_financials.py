"""
ingestion/bctc_vnstock/crawl_financials.py

Tải BCTC (KQKD, CDKT, LCTT, Chỉ số) từ vnstock 4.x và lưu Parquet lên MinIO.
Nguồn: VCI — trả về đủ 8 năm (2018-2025) với Community tier.
"""
from __future__ import annotations

import io
import logging
import os
import sys
import time
import warnings
import yaml
from pathlib import Path
from typing import Optional

import boto3
import pandas as pd
import vnai
from botocore.client import Config
from dotenv import load_dotenv

# ── Tắt warning không cần thiết ──────────────────────────────────────────────
warnings.filterwarnings("ignore", category=FutureWarning)
try:
    pd.set_option("future.no_silent_downcasting", True)
except Exception:
    pass

# ── Cấu hình đường dẫn ───────────────────────────────────────────────────────
ROOT_DIR = str(Path(__file__).resolve().parent.parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

load_dotenv()

# ── Biến môi trường ───────────────────────────────────────────────────────────
MINIO_ENDPOINT         = os.getenv("MINIO_ENDPOINT")
MINIO_ACCESS_KEY       = os.getenv("MINIO_ACCESS_KEY")
MINIO_SECRET_KEY       = os.getenv("MINIO_SECRET_KEY")
MINIO_BUCKET_RAW       = os.getenv("MINIO_BUCKET_RAW",       "data-raw")
MINIO_FINANCIAL_PREFIX = os.getenv("MINIO_FINANCIAL_PREFIX", "raw/financials")

# ── Tham số crawl ─────────────────────────────────────────────────────────────
SOURCE     = os.getenv("BCTC_SOURCE",     "VCI")
PERIOD     = os.getenv("BCTC_PERIOD",     "year")
START_YEAR = int(os.getenv("BCTC_START_YEAR", "2019"))
DELAY      = float(os.getenv("BCTC_DELAY",    "1.0"))
MAX_RETRY  = int(os.getenv("BCTC_MAX_RETRY",  "3"))

ETF_PREFIXES = ("FU", "E1V")

REPORT_TYPES: dict[str, str] = {
    "income_statement": "income_statement",
    "balance_sheet":    "balance_sheet",
    "cash_flow":        "cash_flow",
    "ratio":            "ratio",
}

logger = logging.getLogger(__name__)


# ── Bộ định dạng màu sắc cho Terminal (ANSI Color Formatter) ──────────────────

class ColorFormatter(logging.Formatter):
    """ Tự động nhuộm màu ĐỎ cho WARNING/ERROR trên Terminal, giữ nguyên INFO """
    RED = "\033[91m"
    YELLOW = "\033[93m"
    RESET = "\033[0m"

    def format(self, record):
        original_msg = super().format(record)
        if record.levelno == logging.ERROR:
            return f"{self.RED}{original_msg}{self.RESET}"
        elif record.levelno == logging.WARNING:
            return f"{self.YELLOW}{original_msg}{self.RESET}"
        return original_msg


# ── MinIO helpers ─────────────────────────────────────────────────────────────

def make_s3_client():
    return boto3.client(
        "s3",
        endpoint_url=f"http://{MINIO_ENDPOINT}",
        aws_access_key_id=MINIO_ACCESS_KEY,
        aws_secret_access_key=MINIO_SECRET_KEY,
        config=Config(signature_version="s3v4"),
        region_name="us-east-1",
    )


def object_exists(s3, bucket: str, key: str) -> bool:
    try:
        s3.head_object(Bucket=bucket, Key=key)
        return True
    except Exception:
        return False


# ── DataFrame helpers ─────────────────────────────────────────────────────────

def flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Flatten MultiIndex columns về dạng phẳng."""
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [
            "_".join(str(lvl) for lvl in col if lvl != "").strip("_")
            for col in df.columns
        ]
    df.columns = [str(c) for c in df.columns]
    return df


def dedup_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Đổi tên cột trùng: '2018' -> '2018', '2018_1', '2018_2'"""
    if not df.columns.duplicated().any():
        return df
    seen: dict[str, int] = {}
    new_cols = []
    for col in df.columns:
        if col in seen:
            seen[col] += 1
            new_cols.append(f"{col}_{seen[col]}")
        else:
            seen[col] = 0
            new_cols.append(col)
    df.columns = new_cols
    return df


def clean_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Chuẩn hóa kiểu dữ liệu nghiêm ngặt để bảo vệ PyArrow."""
    for col in df.columns:
        if df[col].dtype == object:
            non_null_vals = df[col].dropna()
            if non_null_vals.empty:
                df[col] = pd.array([None] * len(df), dtype=pd.Float64Dtype())
                continue
            converted = pd.to_numeric(non_null_vals, errors="coerce")
            if converted.notna().all():
                df[col] = pd.to_numeric(df[col], errors="coerce")
            else:
                df[col] = df[col].astype(pd.StringDtype())
    return df


def prepare_for_parquet(df: pd.DataFrame, ticker: str) -> pd.DataFrame:
    """
    Pipeline chuẩn bị định dạng ma trận phẳng:
    ticker | item_id | item | item_en | các cột kỳ
    """
    df = flatten_columns(df)

    if df.index.name or isinstance(df.index, pd.MultiIndex):
        df = df.reset_index()

    df = dedup_columns(df)
    df["ticker"] = ticker

    base_cols = ["ticker", "item_id", "item", "item_en"]
    existing_base = [c for c in base_cols if c in df.columns]
    other_cols = [c for c in df.columns if c not in existing_base]
    df = df[existing_base + other_cols]

    df = clean_dataframe(df)
    return df


def upload_parquet(s3, df: pd.DataFrame, bucket: str, key: str) -> None:
    """ Tải file Parquet lên MinIO bảo vệ bộ đệm và tính toán Content-Length chuẩn xác """
    buf = io.BytesIO()
    df.to_parquet(buf, index=False, engine="pyarrow")
    buf.seek(0)
    s3.put_object(Bucket=bucket, Key=key, Body=buf)


# ── vnstock helpers ───────────────────────────────────────────────────────────

def _ensure_vnai() -> None:
    try:
        vnai.accept_vnstock_terms()
    except Exception:
        pass

    api_key = os.getenv("VNSTOCK_API_KEY", "").strip()
    if api_key:
        try:
            vnai.setup_api_key(api_key)
            logger.info(f"vnai API key đã nạp: {api_key[:16]}...")
        except Exception as exc:
            logger.warning(f"Không nạp được API key: {exc}")
    else:
        logger.warning(
            "VNSTOCK_API_KEY không có trong .env — Đang chạy Guest tier (20 req/phút)."
        )


def fetch_report(
    ticker: str,
    report_method: str,
    source: str = SOURCE,
    period: str = PERIOD,
    retries: int = MAX_RETRY,
) -> Optional[pd.DataFrame]:
    from vnstock import Finance

    last_exc: Exception | None = None
    for attempt in range(1, retries + 2):
        try:
            finance = Finance(
                source=source,
                symbol=ticker,
                period=period,
                get_all=True,
                show_log=False,
            )
            df = getattr(finance, report_method)()

            if df is None or df.empty:
                return None

            return prepare_for_parquet(df, ticker)

        except Exception as exc:
            last_exc = exc
            if attempt <= retries:
                wait = 2 ** attempt
                logger.warning(
                    f"   [{ticker}] {report_method} lỗi lần {attempt}/{retries}: {exc} — chờ {wait}s..."
                )
                time.sleep(wait)

    logger.error(f"   [{ticker}] {report_method} thất bại: {last_exc}")
    return None


def filter_by_year(df: pd.DataFrame, start_year: int) -> pd.DataFrame:
    """ Lọc dữ liệu từ start_year đến nay. """
    if "yearReport" in df.columns:
        df = df[pd.to_numeric(df["yearReport"], errors="coerce") >= start_year]
        return df.reset_index(drop=True)

    cols_to_drop = []
    for col in df.columns:
        year_part = col.split("-")[0].split("_")[0]
        if year_part.isdigit() and len(year_part) == 4:
            if int(year_part) < start_year:
                cols_to_drop.append(col)

    if cols_to_drop:
        df = df.drop(columns=cols_to_drop)
    return df


# ── FinancialLoader ───────────────────────────────────────────────────────────

class FinancialLoader:
    def __init__(self, source: str = SOURCE):
        self.source = source
        self._tickers = self._load_ticker_list()
        self.s3 = make_s3_client()
        _ensure_vnai()
        logger.info(
            f"FinancialLoader | source={source} | period={PERIOD} | "
            f"start_year={START_YEAR} | tổng mã={len(self._tickers)}"
        )

    def _load_ticker_list(self) -> list[str]:
        config_path = Path(ROOT_DIR) / "config" / "tickers.yaml"
        with open(config_path, "r", encoding="utf-8") as f:
            all_tickers: list[str] = yaml.safe_load(f).get("tickers", [])
        valid = [t for t in all_tickers if not any(t.startswith(p) for p in ETF_PREFIXES)]
        logger.info(
            f"Tổng mã: {len(all_tickers)} | Bỏ ETF: {len(all_tickers) - len(valid)} | Xử lý: {len(valid)}"
        )
        return valid

    def load_one_ticker(self, ticker: str, force: bool = False) -> dict[str, bool]:
        results: dict[str, bool] = {}

        for method_name, folder in REPORT_TYPES.items():
            key = f"{MINIO_FINANCIAL_PREFIX}/{folder}/{ticker}.parquet"

            if not force and object_exists(self.s3, MINIO_BUCKET_RAW, key):
                logger.info(f"   [{ticker}] {folder} → đã có, bỏ qua")
                results[method_name] = True
                continue

            df = fetch_report(ticker, method_name, source=self.source)

            if df is None:
                results[method_name] = False
                continue

            df = filter_by_year(df, START_YEAR)

            try:
                upload_parquet(self.s3, df, MINIO_BUCKET_RAW, key)
                logger.info(f"   [{ticker}] {folder} → OK ({len(df)} dòng) → {key}")
                results[method_name] = True
            except Exception as exc:
                logger.error(f"   [{ticker}] {folder} → lỗi upload: {exc}")
                results[method_name] = False

            time.sleep(0.3)

        return results

    def load_all_tickers_to_minio(self, force: bool = False) -> None:
        total = len(self._tickers)
        success_list: list[str] = []
        failed_list:  list[str] = []

        logger.info("=" * 60)
        logger.info(f"Bắt đầu crawl BCTC | {total} mã | source={self.source} | period={PERIOD}")
        logger.info("=" * 60)

        for i, ticker in enumerate(self._tickers, 1):
            logger.info(f"[{i}/{total}] {ticker}")
            results = self.load_one_ticker(ticker, force=force)

            if any(results.values()):
                success_list.append(ticker)
            else:
                failed_list.append(ticker)

            time.sleep(DELAY)

        logger.info("=" * 60)
        logger.info(f"Hoàn thành | Thành công: {len(success_list)} | Thất bại: {len(failed_list)}")
        if failed_list:
            logger.warning(
                f"Mã thất bại ({len(failed_list)}): "
                f"{', '.join(failed_list[:30])}{'...' if len(failed_list) > 30 else ''}"
            )
        logger.info("=" * 60)


# ── Entry point (Cấu hình Log đa luồng thông minh) ─────────────────────────────

if __name__ == "__main__":
    # 1. Tạo Root Logger
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    
    log_format = "%(asctime)s [%(levelname)s] %(message)s"
    
    # 2. Handler 1: Đẩy ra Terminal (Có nhuộm màu ĐỎ/VÀNG)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(ColorFormatter(log_format))
    root_logger.addHandler(stream_handler)
    
    # 3. Handler 2: Ghi vào file text bctc_crawl.log (Giữ text sạch, không dính mã màu)
    file_formatter = logging.Formatter(log_format)
    file_handler = logging.FileHandler("bctc_crawl.log", encoding="utf-8")
    file_handler.setFormatter(file_formatter)
    root_logger.addHandler(file_handler)

    import argparse
    parser = argparse.ArgumentParser(description="Crawl BCTC từ vnstock 4.x -> MinIO")
    parser.add_argument("--source", default=SOURCE,      help="VCI hoặc KBS")
    parser.add_argument("--period", default=PERIOD,      help="year hoặc quarter")
    parser.add_argument("--force",  action="store_true", help="Ghi đè dữ liệu")
    parser.add_argument("--ticker", default=None,        help="Chỉ chạy 1 mã cụ thể")
    args = parser.parse_args()

    SOURCE = args.source
    PERIOD = args.period

    loader = FinancialLoader(source=SOURCE)

    if args.ticker:
        result = loader.load_one_ticker(args.ticker.upper(), force=args.force)
        print(result)
    else:
        loader.load_all_tickers_to_minio(force=args.force)