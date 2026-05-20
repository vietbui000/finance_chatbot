import os
import io
import time
from datetime import datetime
import pandas as pd
from config.settings import settings
from utils.minio import minio_client

# Thư viện vnstock của bạn (Hãy đổi tên import cho đúng với hàm cào giá của bạn nếu cần)
# Ví dụ nếu bạn dùng vnstock3: from vnstock3 import Vnstock
# Ở đây tôi giả định bạn dùng hàm lấy giá live quen thuộc:
# try:
#     from vnstock import stock_price  
# except ImportWarning:
#     pass

BUCKET_RAW = "vnstock-data"
PREFIX_RAW = "raw/prices"
SNAPSHOT_PATH = "storage/live_snapshot.json"

# Bộ nhớ tạm lưu dữ liệu trong ngày
trade_buffer = []

def fetch_live_prices_to_buffer():
    """Hàm chủ động gọi API lấy giá hiện tại của thị trường"""
    global trade_buffer
    try:
        current_time = datetime.now()
        
        # 🟢 BẠN THAY HÀM CÀO GIÁ LIVE THỰC TẾ CỦA VNSTOCK VÀO ĐÂY NHÉ
        # Giả sử hàm trả về một DataFrame chứa bảng giá hiện tại của các mã
        # df_live = stock_price(symbol='AAA,FPT,HPG...', gtype='stock') 
        
        # --- ĐOẠN CODE GIẢ LẬP ĐỂ TEST (Xóa đi khi bạn lắp hàm vnstock thật vào) ---
        df_live = pd.DataFrame([
            {"ticker": "FPT", "close": 135.5, "volume": 25000},
            {"ticker": "AAA", "close": 11.2, "volume": 12000},
            {"ticker": "HPG", "close": 29.3, "volume": 45000}
        ])
        # -----------------------------------------------------------------------

        if df_live.empty:
            return

        # Chuẩn hóa dữ liệu để nạp vào hệ thống
        df_live['ticker'] = df_live['ticker'].str.upper()
        df_live['date'] = current_time.strftime("%Y-%m-%d")
        df_live['time'] = current_time.strftime("%H:%M:%S")
        
        # Điền các cột còn lại nếu thiếu để khớp cấu trúc Ohlcv
        for col in ['open', 'high', 'low']:
            if col not in df_live.columns:
                df_live[col] = df_live['close']

        # 1. Lưu vào đại bộ nhớ đệm trong ngày
        records = df_live.to_dict(orient='records')
        trade_buffer.extend(records)

        # 2. Ghi đè nhanh vào Live Snapshot để Chatbot ăn ngay dữ liệu mới nhất
        import json
        os.makedirs("storage", exist_ok=True)
        
        snapshot_data = {}
        if os.path.exists(SNAPSHOT_PATH):
            with open(SNAPSHOT_PATH, "r", encoding="utf-8") as f:
                try: snapshot_data = json.load(f)
                except: pass

        for row in records:
            snapshot_data[row['ticker']] = {
                "price": row['close'],
                "volume": row['volume'],
                "updated_at": f"{row['date']} {row['time']}"
            }

        with open(SNAPSHOT_PATH, "w", encoding="utf-8") as f:
            json.dump(snapshot_data, f, ensure_ascii=False, indent=4)
            
        print(f"⚡ [Live] Đã nạp thành công {len(records)} mã vào snapshot lúc {df_live['time'].iloc[0]}")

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
    
    # Gom nhóm theo mã để nhét vào đúng folder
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
                df_final = pd.concat([df_existing, df_group], ignore_index=True)
            except Exception:
                df_final = df_group
                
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
    print("🚀 Khởi động động cơ Realtime Fast-Polling Client...")
    print("💡 Nhấn Ctrl + C để dừng và tự động đồng bộ dữ liệu lên MinIO.")
    
    while True:
        try:
            current_hour = datetime.now().hour
            current_minute = datetime.now().minute
            
            # Kiểm tra thời gian: Chỉ cào trong giờ hành chính (9h00 - 15h00) từ Thứ 2 đến Thứ 6
            # (Bạn có thể tạm comment điều kiện này lại nếu muốn test ngay trong đêm)
            # if 9 <= current_hour <= 15:
            
            fetch_live_prices_to_buffer()
            
            # Cứ 2 giây bắn tỉa gọi API một lần
            time.sleep(2)
            
        except KeyboardInterrupt:
            print("\n🛑 Nhận lệnh dừng từ người dùng. Tiến hành thu dọn tàn cuộc và đẩy dữ liệu lên MinIO...")
            flush_buffer_to_minio()
            break
        except Exception as e:
            print(f"⚠️ Vòng lặp gặp lỗi: {e}. Thử lại sau 5 giây...")
            time.sleep(5)

if __name__ == "__main__":
    main()