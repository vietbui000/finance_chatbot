from config.settings import settings
from processing.utils import get_minio_client

def create_empty_folder(s3_client, bucket_name, folder_path):
    """
    Tạo thư mục rỗng trên MinIO/S3.
    Bản chất là tạo ra một Object 0 byte với tên kết thúc bằng dấu gạch chéo '/'.
    """
    # Đảm bảo đường dẫn luôn kết thúc bằng '/'
    if not folder_path.endswith('/'):
        folder_path += '/'
        
    try:
        # Ghi một file rỗng (Body=b'') lên Cloud
        s3_client.put_object(Bucket=bucket_name, Key=folder_path, Body=b'')
        print(f"✅ Đã tạo thành công thư mục: {folder_path} (trong bucket '{bucket_name}')")
    except Exception as e:
        print(f"❌ Lỗi khi tạo thư mục {folder_path}: {str(e)}")

if __name__ == "__main__":
    # Lấy client kết nối từ hộp công cụ utils
    s3 = get_minio_client()
    
    # Lấy tên bucket từ cấu hình (hiện tại của bạn là 'project3')
    bucket = settings.minio.bucket_processed
    
    print("🛠️ Bắt đầu khởi tạo cấu trúc thư mục trên MinIO...")
    
    # 1. Tạo thư mục 'processed' (Đồng cấp với thư mục 'raw')
    create_empty_folder(s3, bucket, "processed/")
    
    # 2. Tạo sẵn các thư mục con bên trong 'processed' để dùng dần
    create_empty_folder(s3, bucket, "processed/ssi/")
    create_empty_folder(s3, bucket, "processed/prices/")
    create_empty_folder(s3, bucket, "processed/financials/")
    
    print("🎉 Hoàn tất! Hãy mở giao diện web của MinIO để kiểm tra thành quả.")