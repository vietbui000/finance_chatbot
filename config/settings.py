import os
from dotenv import load_dotenv

# Tự động tìm và load các biến môi trường từ file .env
load_dotenv()

class AppSettings:
    environment: str = os.getenv("ENVIRONMENT", "development")
    historical_days: int = int(os.getenv("HISTORICAL_DAYS", 365))
    vnstock_api_key: str = os.getenv("VNSTOCK_API_KEY", "")

class MinioSettings:
    # 1. Thông tin kết nối hạ tầng (Đã map chuẩn xác theo .env của bạn)
    endpoint: str = os.getenv("MINIO_ENDPOINT", "localhost:9000")
    access_key: str = os.getenv("MINIO_ACCESS_KEY", "")
    secret_key: str = os.getenv("MINIO_SECRET_KEY", "")
    
    # Ép kiểu về Boolean: True nếu .env ghi True, ngược lại là False
    secure: bool = os.getenv("MINIO_SECURE", "True").lower() == "true"
    
    # 2. Tên các Bucket quản lý vùng dữ liệu
    bucket_raw: str = os.getenv("MINIO_BUCKET_RAW", "project3")
    bucket_processed: str = os.getenv("MINIO_BUCKET_PROCESSED", "project3")

    # 3. Phân khu đường dẫn (Prefixes) - Bổ sung để phục vụ cho Layer 2 & 3
    price_prefix: str = os.getenv("MINIO_PRICE_HISTORICAL_PREFIX", "raw/prices")
    financial_prefix: str = os.getenv("MINIO_FINANCIAL_PREFIX", "raw/financials")
    news_prefix: str = os.getenv("MINIO_NEWS_HISTORICAL_PREFIX", "raw/ssi")

class Settings:
    app = AppSettings()
    minio = MinioSettings()

# Khởi tạo một đối tượng settings duy nhất để dùng chung cho toàn bộ dự án
settings = Settings()