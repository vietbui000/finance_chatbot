import os
from dotenv import load_dotenv

# Load các biến môi trường từ file .env
load_dotenv()

class AppSettings:
    # Số ngày lịch sử mặc định cần lấy nếu không truyền start_date
    historical_days: int = 365 

class MinioSettings:
    # Lấy từ file .env, nếu không có thì dùng giá trị mặc định
    endpoint: str = os.getenv("S3_ENDPOINT_URL", "http://localhost:9000")
    access_key: str = os.getenv("AWS_ACCESS_KEY_ID", "minioadmin")
    secret_key: str = os.getenv("AWS_SECRET_ACCESS_KEY", "minioadmin")
    
    # 🌟 Giữ nguyên bucket chứa dữ liệu thô
    bucket_raw: str = os.getenv("S3_BUCKET_RAW", "vnstock-data")
    
    # 🌟 THÊM DÒNG NÀY: Để map với biến S3_BUCKET_PROCESSED trong .env
    bucket_processed: str = os.getenv("S3_BUCKET_PROCESSED", "vnstock-features")

class Settings:
    app = AppSettings()
    minio = MinioSettings()

# Khởi tạo một đối tượng settings duy nhất để dùng chung cho toàn bộ dự án
settings = Settings()