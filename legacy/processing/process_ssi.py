import os
import io
import json
import re
import pandas as pd
from bs4 import BeautifulSoup
from minio import Minio
from dotenv import load_dotenv

# ==============================================================================
# 1. CẤU HÌNH & KẾT NỐI HỆ THỐNG
# ==============================================================================
# Load các biến môi trường từ file .env hiện tại của bác
load_dotenv()

MINIO_ENDPOINT = os.getenv("MINIO_ENDPOINT")
MINIO_ACCESS_KEY = os.getenv("MINIO_ACCESS_KEY")
MINIO_SECRET_KEY = os.getenv("MINIO_SECRET_KEY")
MINIO_SECURE = os.getenv("MINIO_SECURE", "True").lower() == "true"

BUCKET_NAME = os.getenv("MINIO_BUCKET_RAW")  # project3
RAW_PREFIX = os.getenv("MINIO_NEWS_HISTORICAL_PREFIX")  # raw/ssi

# Hardcode đường dẫn đích (Master File) để không cần sửa file .env
MASTER_SSI_KEY = "processed/ssi/master_ssi.parquet"

# Khởi tạo MinIO Client
minio_client = Minio(
    MINIO_ENDPOINT,
    access_key=MINIO_ACCESS_KEY,
    secret_key=MINIO_SECRET_KEY,
    secure=MINIO_SECURE
)

# ==============================================================================
# 2. HÀM TIỆN ÍCH LÀM SẠCH TEXT CHUYÊN SÂU
# ==============================================================================
def clean_html_and_text(text):
    """Bóc HTML, xóa footer hệ thống và làm sạch khoảng trắng."""
    if not text or pd.isna(text):
        return ""
    
    # 1. Xóa phần footer rác của hệ thống sinh tự động (thường có chuỗi '---')
    if "-----------------" in text:
        text = text.split("-----------------")[0]
        
    # 2. Bóc tách thẻ HTML (chuyển <table>, <a>, <p> thành text thuần)
    soup = BeautifulSoup(text, "html.parser")
    cleaned_text = soup.get_text(separator=" ")
    
    # 3. Dọn dẹp các khoảng trắng thừa (\n, \r, \t, nhiều dấu cách liên tiếp)
    cleaned_text = re.sub(r'\s+', ' ', cleaned_text)
    
    return cleaned_text.strip()

# ==============================================================================
# 3. QUY TRÌNH CHÍNH: XỬ LÝ & GỘP FILE MASTER
# ==============================================================================
def process_and_merge_news():
    print("🚀 BẮT ĐẦU: Xử lý và gộp dữ liệu Tin tức (News Master)")
    
    # Lấy danh sách toàn bộ file trong thư mục raw/ssi/
    try:
        objects = minio_client.list_objects(BUCKET_NAME, prefix=RAW_PREFIX, recursive=True)
    except Exception as e:
        print(f"❌ Lỗi kết nối MinIO khi đọc thư mục thô: {e}")
        return

    all_news_records = []
    
    # BƯỚC 1: EXTRACT (Đọc dữ liệu thô)
    for obj in objects:
        if not obj.object_name.endswith('.json'):
            continue
            
        print(f"📦 Đang tải và đọc file: {obj.object_name}")
        response = minio_client.get_object(BUCKET_NAME, obj.object_name)
        try:
            file_data = response.read().decode('utf-8')
            json_data = json.loads(file_data)
            
            # Đảm bảo format luôn là List (dù file json chứa 1 object hay list object)
            if isinstance(json_data, dict):
                json_data = [json_data]
                
            all_news_records.extend(json_data)
        except Exception as e:
            print(f"⚠️ Lỗi đọc file {obj.object_name}: {e}")
        finally:
            response.close()
            response.release_conn()

    if not all_news_records:
        print("❌ Không tìm thấy dữ liệu tin tức thô nào. Hãy kiểm tra lại thư mục raw/ssi/")
        return

    # Convert thành Pandas DataFrame
    df = pd.DataFrame(all_news_records)
    print(f"\n📊 Đã gom thành công tổng cộng {len(df)} bản tin thô.")

    # BƯỚC 2: TRANSFORM (Làm sạch & Chuẩn hóa)
    print("✨ Đang tiến hành làm sạch Text và bóc HTML...")
    
    # Đổi tên cột cho chuẩn format Database
    df = df.rename(columns={
        'newId': 'news_id',
        'symbol': 'ticker',
        'newsSource': 'source',
        'publicDate': 'public_date'
    })
    
    # Xử lý các trường dữ liệu bị Null (tránh lỗi khi đưa vào Model AI)
    df['title'] = df['title'].fillna("Tin công bố doanh nghiệp")
    df['fullContent'] = df['fullContent'].fillna("")
    df['source'] = df['source'].fillna("Khác")
    
    # Áp dụng hàm dọn rác HTML cho 2 cột Text
    df['title'] = df['title'].apply(clean_html_and_text)
    df['content'] = df['fullContent'].apply(clean_html_and_text)
    
    # Ép kiểu Datetime chuẩn ISO cho cột thời gian
    print("📅 Đang chuẩn hóa định dạng thời gian...")
    df['public_date'] = pd.to_datetime(df['public_date'], format='%d/%m/%Y %H:%M:%S', errors='coerce')
    df = df.dropna(subset=['public_date']) # Bỏ các tin bị lỗi ngày tháng quá nặng
    
    # Chỉ giữ lại các cột cần thiết (Bỏ các cột rác như url ảnh, categoryCode...)
    columns_to_keep = ['news_id', 'ticker', 'title', 'content', 'source', 'public_date']
    df = df[columns_to_keep]
    
    # BƯỚC 3: SORT (Bắt buộc để kích hoạt tính năng Filter truy vấn nhanh của Parquet)
    print("🧩 Đang sắp xếp dữ liệu theo Mã cổ phiếu và Thời gian (Predicate Pushdown Prep)...")
    df = df.sort_values(by=['ticker', 'public_date'], ascending=[True, False])
    
    # BƯỚC 4: LOAD (Nén Parquet và lưu lên MinIO)
    print("💾 Đang nén dữ liệu thành định dạng Parquet...")
    parquet_buffer = io.BytesIO()
    # Nén snappy siêu nhẹ, dùng pyarrow để tối ưu metadata
    df.to_parquet(parquet_buffer, engine='pyarrow', index=False, compression='snappy')
    parquet_buffer.seek(0)
    
    print(f"⬆️ Đang tải file Master lên MinIO tại: {MASTER_SSI_KEY}")
    try:
        minio_client.put_object(
            bucket_name=BUCKET_NAME,
            object_name=MASTER_SSI_KEY,
            data=parquet_buffer,
            length=len(parquet_buffer.getvalue()),
            content_type='application/octet-stream'
        )
        print("✅ HOÀN TẤT XUẤT SẮC! File master_news.parquet đã sẵn sàng phục vụ AI và Bot.")
    except Exception as e:
        print(f"❌ Lỗi khi upload file lên MinIO: {e}")

if __name__ == "__main__":
    process_and_merge_news()