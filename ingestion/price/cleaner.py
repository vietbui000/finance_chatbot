"""ingestion/price/cleaner.py — Làm sạch OHLCV: dedup, fill gaps, outlier, returns."""
from __future__ import annotations
import io
import logging
import numpy as np
import pandas as pd
from minio import Minio
from config.settings import settings

logger = logging.getLogger(__name__)

# ==========================================
# PART 1: KHỞI TẠO KẾT NỐI MINIO CỦA CHÚNG TA
# ==========================================
minio_host = settings.minio.endpoint.replace("http://", "").replace("https://", "")
minio_client = Minio(
    endpoint=minio_host,
    access_key=settings.minio.access_key,
    secret_key=settings.minio.secret_key,
    secure=False
)

# Khớp chính xác với các biến bucket trong file settings / .env mới
BUCKET_RAW = settings.minio.bucket_raw            # Ăn theo S3_BUCKET_RAW
BUCKET_PROCESSED = settings.minio.bucket_processed    # Ăn theo S3_BUCKET_PROCESSED

# Tên 2 folder thô chứa dữ liệu lịch sử của bạn trên MinIO
FOLDER_PART_1 = "prices"  # Data từ máy 2
FOLDER_PART_2 = "raw"   # Data từ máy 1


# ==========================================
# PART 2: CLASS XỬ LÝ LOGIC CỦA BẠN (Đã tối ưu cho chuỗi thời gian)
# ==========================================
class PriceCleaner:
    def clean(self, df: pd.DataFrame) -> pd.DataFrame:
        if df.empty:
            return df
        # Xâu chuỗi các bước xử lý bằng .pipe() cực đẹp của bạn
        df = (df.copy()
              .pipe(self._dedup)
              .pipe(self._types)
              .pipe(self._fill_gaps)
              .pipe(self._flag_outliers)
              .pipe(self._add_returns))
        return df.sort_values("date").reset_index(drop=True)

    def _dedup(self, df):
        before = len(df)
        # Vì xử lý riêng từng mã nên subset chỉ cần check cột 'date'
        df = df.drop_duplicates(subset=["date"], keep="last")
        if len(df) < before:
            logger.warning("Dropped %d duplicate rows", before - len(df))
        return df

    def _types(self, df):
        df["date"] = pd.to_datetime(df["date"]).dt.date
        for c in ["open", "high", "low", "close"]:
            if c in df.columns:
                df[c] = pd.to_numeric(df[c], errors="coerce")
        if "volume" in df.columns:
            # Tạm thời giữ float để bước fill_gaps sinh ra NaN không bị lỗi kiểu dữ liệu
            df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
        return df

    def _fill_gaps(self, df):
        df["date"] = pd.to_datetime(df["date"])
        df = df.set_index("date")
        
        # Sinh lịch ngày làm việc (bỏ qua Thứ 7, Chủ Nhật) của riêng mã này
        idx = pd.bdate_range(df.index.min(), df.index.max())
        df = df.reindex(idx)
        
        # Điền đầy giá bằng giá đóng cửa của ngày hôm trước (ffill)
        df[["open", "high", "low", "close"]] = df[["open", "high", "low", "close"]].ffill()
        df["volume"] = df["volume"].fillna(0).astype(int)
        df["ticker"] = df["ticker"].ffill()
        
        df.index.name = "date"
        df = df.reset_index()
        df["date"] = df["date"].dt.date
        return df

    def _flag_outliers(self, df):
        if "close" not in df.columns or len(df) < 30:
            return df
        # Tối ưu: Dùng Rolling 30 ngày để tính toán Outlier động theo chuỗi thời gian
        rolling_mean = df["close"].rolling(window=30, min_periods=1).mean()
        rolling_std = df["close"].rolling(window=30, min_periods=1).std()
        
        df["price_zscore"] = np.where(
            rolling_std > 0,
            ((df["close"] - rolling_mean) / rolling_std).round(3),
            0.0
        )
        return df

    def _add_returns(self, df):
        if "close" not in df.columns:
            return df
        c = df["close"].replace(0, np.nan)
        df["return_1d"]  = np.log(c / c.shift(1)).round(6)
        df["return_5d"]  = np.log(c / c.shift(5)).round(6)
        df["return_20d"] = np.log(c / c.shift(20)).round(6)
        # Lấp đầy các ngày đầu tiên bị NaN bằng giá trị 0.0
        df[["return_1d", "return_5d", "return_20d"]] = df[["return_1d", "return_5d", "return_20d"]].fillna(0.0)
        return df


# ==========================================
# PART 3: LUỒNG XỬ LÝ DÒ TÌM FILE TỰ ĐỘNG THEO FOLDER
# ==========================================

PREFIX_PART_1 = "prices"      # Folder dữ liệu 2010 - 2016
PREFIX_PART_2 = "raw/prices"  # Folder dữ liệu 2016 - nay

def load_parquet_by_prefix(bucket: str, folder_prefix: str) -> pd.DataFrame:
    """
    Đi thẳng vào folder của mã cổ phiếu, tìm bất kỳ file .parquet nào 
    có trong đó để đọc, bất kể file đó tên là gì.
    """
    try:
        # Quét các object nằm trực tiếp trong folder của mã này
        objects = minio_client.list_objects(bucket, prefix=f"{folder_prefix}/", recursive=True)
        for obj in objects:
            if obj.object_name.endswith(".parquet"):
                # Thấy file parquet là bốc lên đọc ngay!
                response = minio_client.get_object(bucket, obj.object_name)
                data = io.BytesIO(response.read())
                response.close()
                response.release_conn()
                return pd.read_parquet(data)
    except Exception:
        pass
    return pd.DataFrame()

def main():
    print("🚀 Bắt đầu chiến dịch GỘP & LÀM SẠCH tự động dò tên file...")
    
    cleaner = PriceCleaner()
    all_tickers = set()
    
    try:
        # Quét folder raw/prices để trích xuất danh sách mã cổ phiếu từ tên folder
        objects = minio_client.list_objects(BUCKET_RAW, prefix=f"{PREFIX_PART_2}/", recursive=True)
        for obj in objects:
            path = obj.object_name
            if path.endswith(".parquet"):
                parts = path.split("/")
                if len(parts) >= 4:
                    # Lấy tên folder đứng ngay trước file parquet làm mã cổ phiếu
                    ticker = parts[-2]
                    all_tickers.add(ticker.upper())
    except Exception as e:
        print(f"❌ Không thể quét danh sách mã trên MinIO: {e}")
        return

    total_tickers = len(all_tickers)
    print(f"📂 Phát hiện tổng cộng {total_tickers} mã cổ phiếu cần xử lý.")
    
    if total_tickers == 0:
        print("⚠️ Cảnh báo: Không tìm thấy folder chứa file .parquet nào.")
        return

    if not minio_client.bucket_exists(BUCKET_PROCESSED):
        minio_client.make_bucket(BUCKET_PROCESSED)
        
    success_count = 0
    
    for idx, ticker in enumerate(sorted(list(all_tickers)), 1):
        print(f"[{idx}/{total_tickers}] Đang gộp & làm sạch mã: {ticker}...", end="")
        try:
            # Chỉ định đường dẫn folder cha của từng giai đoạn
            folder_part1 = f"{PREFIX_PART_1}/{ticker}"
            folder_part2 = f"{PREFIX_PART_2}/{ticker}"
            
            # Tự động dò tìm và đọc file bên trong folder
            df1 = load_parquet_by_prefix(BUCKET_RAW, folder_part1)
            df2 = load_parquet_by_prefix(BUCKET_RAW, folder_part2)
            
            # Kiểm tra: Chỉ cần 1 trong 2 nguồn có dữ liệu là xử lý được (phòng khi mã mới lên sàn sau 2016)
            if df1.empty and df2.empty:
                print(" -> ❌ Lỗi: Cả 2 folder đều trống rỗng")
                continue
                
            # Gộp dữ liệu lịch sử
            df_combined = pd.concat([df1, df2], ignore_index=True)
            
            # Ép tên cột về chữ thường để khớp với PriceCleaner của bạn
            df_combined.columns = [col.lower() for col in df_combined.columns]
            
            # Chạy bộ lọc PriceCleaner của bạn
            df_cleaned = cleaner.clean(df_combined)
            
            # Đường dẫn file đầu ra sạch sẽ: vnstock-features -> prices/AAA_clean.parquet
            object_clean = f"prices/{ticker}_clean.parquet"
            
            # Lưu lên MinIO
            cleaned_buffer = io.BytesIO()
            df_cleaned.to_parquet(cleaned_buffer, index=False, compression='snappy')
            cleaned_bytes = cleaned_buffer.getvalue()
            cleaned_stream = io.BytesIO(cleaned_bytes)
            
            minio_client.put_object(
                bucket_name=BUCKET_PROCESSED,
                object_name=object_clean,
                data=cleaned_stream,
                length=len(cleaned_bytes),
                content_type="application/octet-stream"
            )
            print(" -> ✅ Xong!")
            success_count += 1
            
        except Exception as e:
            print(f" -> ❌ Lỗi xử lý chi tiết: {e}")
            
    print(f"\n🏁 Chiến dịch hoàn tất! Đã gộp và làm sạch thành công {success_count}/{total_tickers} mã cổ phiếu.")

if __name__ == "__main__":
    main()