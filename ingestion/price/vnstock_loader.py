"""
ingestion/price/vnstock_loader.py
Tải dữ liệu giá OHLCV từ HOSE/HNX/UPCOM qua thư viện vnstock (Phiên bản 0.2.8.2).

Chức năng:
- Tải lịch sử OHLCV cho một ticker hoặc toàn bộ danh sách
- Tải dữ liệu real-time (giá hiện tại)
- Ghi kết quả ra MinIO s3://raw/price/...
"""
from __future__ import annotations

import os
import sys
import time
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import pandas as pd
import yaml

# ==============================================================================
# HỆ THỐNG PHÒNG VỆ ĐƯỜNG DẪN (PYTHONPATH FIX)
# Tự động tính toán ngược 3 tầng để đưa thư mục gốc 'finance_chatbot' vào sys.path
# ==============================================================================
ROOT_DIR = str(Path(__file__).resolve().parent.parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

# Các module nội bộ chạy mượt mà không lo lỗi ModuleNotFoundError
from config.settings import settings
from ingestion.storage import storage

logger = logging.getLogger(__name__)

# Cột chuẩn đầu ra — nhất quán trên toàn pipeline
OHLCV_COLUMNS = ["ticker", "date", "open", "high", "low", "close", "volume", "value"]


class PriceLoader:
    """
    Load dữ liệu OHLCV từ vnstock (HOSE + HNX + UPCOM).
    Đã được điều chỉnh tương thích 100% với vnstock phiên bản ổn định 0.2.8.2.
    """

    def __init__(self, source: str = "VCI"):
        """
        source: nguồn dữ liệu vnstock 0.2.8.2 hỗ trợ — 'VCI' hoặc 'TCBS'
        """
        self.source = source
        self._tickers = self._load_ticker_list()

    def _load_ticker_list(self) -> list[str]:
        """Đọc danh sách tickers từ config/tickers.yaml."""
        config_path = os.path.join(ROOT_DIR, "config", "tickers.yaml")
        if not os.path.exists(config_path):
            logger.error("❌ Không tìm thấy file cấu hình tại: %s", config_path)
            return []

        with open(config_path, encoding="utf-8") as f:
            cfg = yaml.safe_load(f)
            
        if not cfg:
            return []

        tickers = []
        for sector, symbols in cfg.items():
            if sector not in ("exchanges",) and isinstance(symbols, list):
                tickers.extend(symbols)
        return sorted(set(tickers))

    # ─── Core load ────────────────────────────────────────────────────────────

    def load_history(
        self,
        ticker: str,
        start: str,
        end: Optional[str] = None,
        interval: str = "1D",
    ) -> pd.DataFrame:
        """
        Tải OHLCV lịch sử cho một ticker sử dụng hàm stock_historical_data (bản 0.2.8.2).
        """
        end = end or date.today().strftime("%Y-%m-%d")
        logger.info("Loading %s  %s → %s  [%s]", ticker, start, end, self.source)

        try:
            # Import lazy hàm của phiên bản vnstock 0.2.8.2
            from vnstock import stock_historical_data  

            # Gọi hàm lấy dữ liệu chuẩn của bản cũ
            raw = stock_historical_data(
                symbol=ticker,
                start_date=start,
                end_date=end,
                resolution=interval, # '1D', '1W', '1M'
                type="stock"
            )
            
            if raw is None or raw.empty:
                return pd.DataFrame()
                
            df = self._normalize(raw, ticker)
            logger.info("  → %d rows for %s", len(df), ticker)
            return df

        except ImportError:
            logger.error("vnstock chưa được cài hoặc sai phiên bản. Chạy: pip install vnstock==0.2.8.2")
            raise
        except Exception as exc:
            logger.error("Lỗi khi tải %s: %s", ticker, exc)
            return pd.DataFrame()

    def load_realtime(self, tickers: Optional[list[str]] = None) -> pd.DataFrame:
        """
        Lấy giá khớp gần nhất (real-time / snapshot) cho nhiều tickers dựa trên bản 0.2.8.2.
        Sử dụng hàm stock_data_hist của bản cũ để giả lập lấy giá intraday.
        """
        tickers = tickers or self._tickers
        logger.info("Loading realtime prices for %d tickers", len(tickers))

        try:
            from vnstock import stock_data_hist

            frames = []
            for ticker in tickers:
                try:
                    # Lấy dữ liệu tick gần nhất của ngày hôm nay
                    price = stock_data_hist(
                        symbol=ticker,
                        start_date=date.today().strftime("%Y-%m-%d"),
                        end_date=date.today().strftime("%Y-%m-%d"),
                        resolution="1", # 1 phút
                        type="stock"
                    )
                    if price is not None and not price.empty:
                        frames.append(
                            pd.DataFrame(
                                {
                                    "ticker": [ticker],
                                    "time": [pd.Timestamp.now(tz="Asia/Ho_Chi_Minh")],
                                    "price": [price["close"].iloc[-1]],
                                    "volume": [price["volume"].iloc[-1]],
                                }
                            )
                        )
                    time.sleep(0.3) # Phanh nhẹ chống nghẽn mạch
                except Exception as e:
                    logger.warning("Skip %s realtime: %s", ticker, e)

            return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

        except ImportError:
            logger.error("vnstock chưa được cài.")
            raise

    # ─── Batch load → MinIO ───────────────────────────────────────────────────

    def load_all_tickers_to_minio(
        self,
        start: Optional[str] = None,
        end: Optional[str] = None,
        skip_existing: bool = True,
    ) -> dict[str, str]:
        """
        Tải lịch sử tất cả các mã cổ phiếu và đẩy thẳng lên MinIO.
        """
        if start is None:
            days = settings.app.historical_days
            start = (date.today() - timedelta(days=days)).strftime("%Y-%m-%d")
        end = end or date.today().strftime("%Y-%m-%d")

        results: dict[str, str] = {}
        failed: list[str] = []

        print(f"🚀 Khởi động luồng ETL cho {len(self._tickers)} mã cổ phiếu...")

        for index, ticker in enumerate(self._tickers, start=1):
            key = storage.price_key(ticker, date.today())

            if skip_existing and storage.exists(settings.minio.bucket_raw, key):
                logger.info("[%d/%d] Skip %s — đã có trên MinIO", index, len(self._tickers), ticker)
                results[ticker] = f"s3://{settings.minio.bucket_raw}/{key}"
                continue

            try:
                df = self.load_history(ticker, start=start, end=end)
                if df.empty:
                    logger.warning("[%d/%d] Dữ liệu trống cho %s — bỏ qua", index, len(self._tickers), ticker)
                    continue

                path = storage.upload_dataframe(
                    df,
                    bucket=settings.minio.bucket_raw,
                    key=key,
                )
                results[ticker] = path
                logger.info("[%d/%d] ✅ Đã đẩy %s lên MinIO thành công.", index, len(self._tickers), ticker)

                # PHANH CHỐNG KHÓA IP: Nghỉ 1.5 giây danh dự
                time.sleep(1.5)

            except Exception as exc:
                logger.error("FAIL %s: %s", ticker, exc)
                failed.append(ticker)

        logger.info(
            " Done: %d thành công / %d thất bại", len(results), len(failed)
        )
        if failed:
            logger.warning("Tickers lỗi: %s", ", ".join(failed))

        return results

    def load_incremental(self, tickers: Optional[list[str]] = None) -> dict[str, str]:
        """
        Tải dữ liệu ngày hôm qua (Sử dụng cho Airflow daily DAG).
        """
        yesterday = (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
        tickers = tickers or self._tickers
        results = {}

        for ticker in tickers:
            try:
                df = self.load_history(ticker, start=yesterday, end=yesterday)
                if df.empty:
                    continue
                key = storage.price_key(ticker, date.today() - timedelta(days=1))
                path = storage.upload_dataframe(
                    df, bucket=settings.minio.bucket_raw, key=key
                )
                results[ticker] = path
                time.sleep(1.5) # Giữ phanh an toàn cho luồng tự động
            except Exception as exc:
                logger.error("Incremental fail %s: %s", ticker, exc)

        return results

    # ─── Normalize ────────────────────────────────────────────────────────────

    def _normalize(self, raw: pd.DataFrame, ticker: str) -> pd.DataFrame:
        """
        Chuẩn hóa dữ liệu thô từ vnstock 0.2.8.2 về cấu trúc chung của hệ thống.
        """
        df = raw.copy()

        # Áp dụng đổi tên cột của bản cũ
        rename_map = {
            "time": "date",
            "tradingDate": "date",
            "time": "date",
        }
        df = df.rename(columns=rename_map)

        if "date" in df.columns:
            df["date"] = pd.to_datetime(df["date"]).dt.date

        df["ticker"] = ticker.upper()

        # Lọc các cột chuẩn
        cols_available = [c for c in OHLCV_COLUMNS if c in df.columns]
        df = df[cols_available].copy()

        # Loại bỏ ngày nghỉ không giao dịch
        if "volume" in df.columns:
            df = df[df["volume"] > 0]

        df = df.sort_values("date").reset_index(drop=True)
        return df


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, 
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    
    loader = PriceLoader()
    print(f"🔥 Tổng số mã đã nhận diện từ file cấu hình: {len(loader._tickers)}")
    
    # 🌟 SỬA TẠI ĐÂY: Ép lấy từ 2016 và ĐỔI skip_existing thành False
    loader.load_all_tickers_to_minio(
        start="2016-01-01", 
        skip_existing=False  # Ép cỗ máy cào đè lên các file ngắn hạn lúc nãy
    )