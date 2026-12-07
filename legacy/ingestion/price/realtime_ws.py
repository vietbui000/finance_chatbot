import os
import io
import time
import json
import logging
from datetime import datetime, timedelta
import pandas as pd

from config.settings import settings
from utils.minio import minio_client
# Import PriceLoader từ file vnstock_loader của bạn để dùng tính năng vá dữ liệu
from ingestion.price.vnstock_loader import PriceLoader, OHLCV_COLUMNS

logger = logging.getLogger(__name__)

# Cấu hình đồng bộ với hệ thống của bạn
BUCKET_RAW = "vnstock-data"
PREFIX_RAW = "raw/prices"
SNAPSHOT_PATH = "storage/live_snapshot.json"

# Bộ nhớ tạm lưu dữ liệu trong ngày
trade_buffer = []


def fill_historical_gaps(loader: PriceLoader):
    """
    Tự động kiểm tra dữ liệu lịch sử trên MinIO của từng mã cổ phiếu.
    Nếu phát hiện khoảng trống dữ liệu (do tắt máy vài ngày), hàm sẽ tự động cào bù.
    """
    logger.info("🔍 Đang kiểm tra khoảng trống dữ liệu (Historical Gaps) trên MinIO...")
    tickers = loader._tickers
    
    if not tickers:
        logger.warning("📭 Danh sách mã cổ phiếu trống. Bỏ qua bước kiểm tra Gap.")
        return

    success_count = 0
    for ticker in tickers:
        object_name = f"{PREFIX_RAW}/{ticker}/{ticker}.parquet"
        try:
            # 1. Kiểm tra xem mã này đã có file lịch sử trên MinIO chưa
            try:
                response = minio_client.get_object(BUCKET_RAW, object_name)
                df_existing = pd.read_parquet(io.BytesIO(response.read()))
                response.close()
                response.release_conn()
            except Exception:
                # Nếu chưa có file, để file vnstock_loader.py chạy full lo, hoặc bỏ qua
                logger.info(f"ℹ️ Chưa có file lịch sử cho mã {ticker} trên MinIO. Bỏ qua check gap.")
                continue

            if df_existing.empty or 'date' not in df_existing.columns:
                continue

            # 2. Xác định ngày cuối cùng có dữ liệu trong file Parquet
            df_existing['date'] = pd.to_datetime(df_existing['date']).dt.date
            last_date = df_existing['date'].max()
            
            # Ngày cần cào bù bắt đầu từ (Last Date + 1 ngày) cho đến (Hôm qua)
            start_need = last_date + timedelta(days=1)
            end_need = datetime.now().date() - timedelta(days=1)
            
            # Nếu khoảng cách lớn hơn hoặc bằng 1 ngày thì tiến hành vá
            if start_need <= end_need:
                start_str = start_need.strftime("%Y-%m-%d")
                end_str = end_need.strftime("%Y-%m-%d")
                
                logger.info(f"⏳ Phát hiện khoảng trống cho {ticker}: Cào bù từ {start_str} ➔ {end_str}")
                
                # Gọi hàm load_history có sẵn trong file vnstock_loader.py của bạn
                df_gap = loader.load_history(ticker, start=start_str, end=end_str)
                
                if not df_gap.empty:
                    df_gap['date'] = pd.to_datetime(df_gap['date']).dt.date
                    
                    # Gộp dữ liệu cũ và dữ liệu mới cào bù vào làm một
                    df_final = pd.concat([df_existing, df_gap], ignore_index=True)
                    df_final = df_final.sort_values("date").reset_index(drop=True)
                    
                    # Đẩy file đã vá ngược lại lên MinIO
                    buffer = io.BytesIO()
                    df_final.to_parquet(buffer, index=False, compression='snappy')
                    bytes_data = buffer.getvalue()
                    
                    minio_client.put_object(
                        bucket_name=BUCKET_RAW,
                        object_name=object_name,
                        data=io.BytesIO(bytes_data),
                        length=len(bytes_data),
                        content_type="application/octet-stream"
                    )
                    logger.info(f"✅ Đã vá xong dữ liệu thiếu cho mã {ticker}")
                    success_count += 1
                    
                    # Phanh nhẹ 1.5 giây chống khóa IP y hệt file vnstock_loader
                    time.sleep(1.5)
                    
        except Exception as e:
            logger.error(f"❌ Lỗi khi quét hoặc vá gap cho mã {ticker}: {e}")

    logger.info(f"📊 Hoàn thành kiểm tra! Đã vá dữ liệu thành công cho {success_count} mã.")


def fetch_live_prices_to_buffer(loader: PriceLoader):
    """Hàm chủ động gọi API lấy giá hiện tại của thị trường bằng vnstock 0.2.8.2"""
    global trade_buffer
    try:
        current_time = datetime.now()
        tickers = loader._tickers
        
        if not tickers:
            return

        # Sử dụng hàm lấy giá snapshot real-time (hàm load_realtime bạn đã viết trong PriceLoader)
        # Hàm này trả về DataFrame chứa: ticker, time, price, volume
        df_live = loader.load_realtime(tickers)

        if df_live.empty:
            return

        # Chuẩn hóa để nạp vào buffer
        df_live['ticker'] = df_live['ticker'].str.upper()
        df_live['date'] = current_time.strftime("%Y-%m-%d")
        
        # Đổi tên cột 'price' thành 'close' để đồng bộ với cấu trúc OHLCV lịch sử
        if 'price' in df_live.columns:
            df_live = df_live.rename(columns={'price': 'close'})
            
        # Điền các cột OHLCV còn thiếu bằng giá close hiện tại
        for col in ['open', 'high', 'low']:
            if col not in df_live.columns:
                df_live[col] = df_live['close']
        
        # Bổ sung cột 'value' nếu chưa có
        if 'value' not in df_live.columns:
            df_live['value'] = df_live['close'] * df_live['volume']

        # Đảm bảo chỉ lấy các cột chuẩn hệ thống
        cols_available = [c for c in OHLCV_COLUMNS if c in df_live.columns]
        df_live = df_live[cols_available].copy()

        # 1. Lưu vào bộ nhớ đệm trong ngày để cuối phiên tổng hợp
        records = df_live.to_dict(orient='records')
        trade_buffer.extend(records)

        # 2. Ghi đè nhanh vào Live Snapshot file JSON để Chatbot đọc tức thời
        os.makedirs("storage", exist_ok=True)
        snapshot_data = {}
        if os.path.exists(SNAPSHOT_PATH):
            with open(SNAPSHOT_PATH, "r", encoding="utf-8") as f:
                try:
                    snapshot_data = json.load(f)
                except Exception:
                    pass

        for _, row in df_live.iterrows():
            snapshot_data[row['ticker']] = {
                "open": float(row['open']),
                "high": float(row['high']),
                "low": float(row['low']),
                "close": float(row['close']),
                "volume": int(row['volume']),
                "value": float(row['value']),
                "updated_at": current_time.strftime("%Y-%m-%d %H:%M:%S")
            }

        with open(SNAPSHOT_PATH, "w", encoding="utf-8") as f:
            json.dump(snapshot_data, f, ensure_ascii=False, indent=4)
            
        print(f"⚡ [Live] Đã nạp thành công {len(records)} mã vào snapshot lúc {current_time.strftime('%H:%M:%S')}")

    except Exception as e:
        print(f"⚠️ Lỗi khi cào dữ liệu live từ API: {e}")


def flush_buffer_to_minio():
    """Hàm gom dữ liệu cả phiên đẩy lên MinIO khi tắt máy hoặc hết phiên"""
    global trade_buffer
    if not trade_buffer:
        print("📭 Buffer trống rỗng, không có gì để đồng bộ lên MinIO.")
        return
        
    print(f"\n📦 Tiến hành đóng gói {len(trade_buffer)} dòng dữ liệu thu hoạch hôm nay lên MinIO...")
    df_today = pd.DataFrame(trade_buffer)
    
    # Ép kiểu date về string chuẩn để lưu trữ thống nhất
    df_today['date'] = pd.to_datetime(df_today['date']).dt.strftime("%Y-%m-%d")
    
    # Gom nhóm theo mã để nhét vào đúng folder lịch sử dạng gộp file
    grouped = df_today.groupby("ticker")
    success_count = 0
    
    for ticker, df_group in grouped:
        try:
            object_name = f"{PREFIX_RAW}/{ticker}/{ticker}.parquet"
            
            # Đọc file thô cũ trên MinIO xuống để nối thêm vào (Append)
            try:
                response = minio_client.get_object(BUCKET_RAW, object_name)
                df_existing = pd.read_parquet(io.BytesIO(response.read()))
                response.close()
                response.release_conn()
                
                df_existing['date'] = pd.to_datetime(df_existing['date']).dt.strftime("%Y-%m-%d")
                
                # Nối thêm dữ liệu realtime ngày hôm nay vào
                df_final = pd.concat([df_existing, df_group], ignore_index=True)
            except Exception:
                # Nếu chưa có file lịch sử gộp này thì lấy luôn df_group làm gốc
                df_final = df_group
                
            # Loại bỏ trùng lặp nếu trùng lặp bản ghi trong cùng một ngày (giữ lại dòng cuối cùng/mới nhất)
            if 'date' in df_final.columns:
                df_final = df_final.drop_duplicates(subset=['ticker', 'date'], keep='last')
                df_final = df_final.sort_values("date").reset_index(drop=True)

            # Đẩy ngược file thô đã cập nhật lên MinIO
            buffer = io.BytesIO()
            df_final.to_parquet(buffer, index=False, compression='snappy')
            bytes_data = buffer.getvalue()
            
            minio_client.put_object(
                bucket_name=BUCKET_RAW,
                object_name=object_name,
                data=io.BytesIO(bytes_data),
                length=len(bytes_data),
                content_type="application/octet-stream"
            )
            success_count += 1
        except Exception as e:
            print(f"❌ Lỗi ghi file cho mã {ticker}: {e}")
            
    print(f"💾 Hoàn tất đồng bộ! Đã cập nhật file thô cho {success_count} mã lên MinIO.")
    trade_buffer.clear()


def main():
    logging.basicConfig(
        level=logging.INFO, 
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )
    
    print("🚀 Khởi động động cơ Realtime Fast-Polling Client...")
    
    # Khởi tạo PriceLoader từ file vnstock_loader để tái sử dụng cấu hình ticker và hàm load_history
    loader = PriceLoader()
    
    # ─── BƯỚC VÁ DỮ LIỆU THIẾU TỰ ĐỘNG ───
    fill_historical_gaps(loader)
    
    print("💡 Nhấn Ctrl + C để dừng và tự động đồng bộ dữ liệu lên MinIO.")
    
    while True:
        try:
            now = datetime.now()
            # Kiểm tra thời gian: Chỉ cào từ Thứ 2 (0) đến Thứ 6 (4) và trong giờ hành chính (9h00 - 15h00)
            # Bạn có thể tạm thời comment điều kiện if này lại nếu muốn test ngay lập tức ngoài giờ giao dịch.
            if now.weekday() < 5 and (9 <= now.hour <= 15):
                fetch_live_prices_to_buffer(loader)
            
            # Cứ mỗi 10 - 15 giây lấy một lần để tránh bị vnstock / công ty chứng khoán chặn IP vì spam liên tục 2 giây/lần
            time.sleep(10)
            
        except KeyboardInterrupt:
            print("\n🛑 Nhận lệnh dừng từ người dùng. Tiến hành thu dọn tàn cuộc và đẩy dữ liệu lên MinIO...")
            flush_buffer_to_minio()
            break
        except Exception as e:
            print(f"⚠️ Vòng lặp gặp lỗi: {e}. Thử lại sau 5 giây...")
            time.sleep(5)


if __name__ == "__main__":
    main()