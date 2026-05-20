#Nhiệm vụ duy nhất của nó là lo liệu toàn bộ việc giao tiếp, 
# đọc/ghi dữ liệu giữa code Python và kho lưu trữ MinIO (hoặc AWS S3 sau này).

import io
import logging
import boto3
from config.settings import settings

logger = logging.getLogger(__name__)

class StorageManager:
    def __init__(self):
        # Kết nối với MinIO bằng thông tin từ file settings
        self.s3 = boto3.client(
            's3',
            endpoint_url=settings.minio.endpoint,
            aws_access_key_id=settings.minio.access_key,
            aws_secret_access_key=settings.minio.secret_key
        )
        self._ensure_bucket_exists(settings.minio.bucket_raw)

    def _ensure_bucket_exists(self, bucket: str):
        """Kiểm tra và tự động tạo Bucket nếu chưa có."""
        try:
            self.s3.head_bucket(Bucket=bucket)
        except Exception:
            logger.info(f"📦 Đang tạo bucket mới: {bucket}")
            self.s3.create_bucket(Bucket=bucket)

    def price_key(self, ticker: str, as_of_date) -> str:
        """
        Định hình cấu trúc thư mục Data Lake.
        Ví dụ: raw/prices/HPG/2026-05-17.parquet
        """
        date_str = as_of_date.strftime('%Y-%m-%d')
        return f"raw/prices/{ticker}/{date_str}.parquet"

    def exists(self, bucket: str, key: str) -> bool:
        """Kiểm tra xem file đã tồn tại trên MinIO chưa để bỏ qua (Skip)."""
        try:
            self.s3.head_object(Bucket=bucket, Key=key)
            return True
        except Exception:
            return False

    def upload_dataframe(self, df, bucket: str, key: str) -> str:
        """Biến DataFrame thành Parquet trên RAM và đẩy lên MinIO."""
        # 1. Tạo một vùng nhớ đệm (Buffer) trên RAM
        buffer = io.BytesIO()
        
        # 2. Lưu df thành dạng parquet vào vùng nhớ đệm này
        df.to_parquet(buffer, engine='pyarrow', index=False)
        
        # 3. Đưa con trỏ đọc về đầu vùng nhớ để chuẩn bị gửi đi
        buffer.seek(0)
        
        # 4. Đẩy thẳng từ RAM lên MinIO
        self.s3.upload_fileobj(buffer, bucket, key)
        
        return f"s3://{bucket}/{key}"

# Khởi tạo object dùng chung
storage = StorageManager()