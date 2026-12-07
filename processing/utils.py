import os
import sys
import yaml
import boto3

# --- BƯỚC 1: ĐỊNH VỊ THƯ MỤC GỐC ---
# __file__ là utils.py -> lùi 1 cấp ra processing/ -> lùi 1 cấp nữa ra vn-stock-advisor/
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Đẩy thư mục gốc vào hệ thống Python để đảm bảo import config/settings.py không bị lỗi
if BASE_DIR not in sys.path:
    sys.path.append(BASE_DIR)

from config.settings import settings

# --- BƯỚC 2: CÁC HÀM CÔNG CỤ DÙNG CHUNG ---

def get_minio_client():
    """
    Khởi tạo và trả về MinIO Client dựa trên cấu hình tập trung
    """
    protocol = "https" if settings.minio.secure else "http"
    url = f"{protocol}://{settings.minio.endpoint}"
    
    return boto3.client(
        's3',
        endpoint_url=url,
        aws_access_key_id=settings.minio.access_key,
        aws_secret_access_key=settings.minio.secret_key,
        config=boto3.session.Config(signature_version='s3v4')
    )

def load_all_tickers(yaml_filename="tickers.yaml"):
    """
    Đọc file tickers.yaml từ thư mục gốc và bóc tách ra một danh sách phẳng (flat list) 
    chứa tất cả các mã cổ phiếu.
    """
    # Nối chính xác thư mục gốc với tên file
    yaml_path = os.path.join(BASE_DIR, yaml_filename)
    
    if not os.path.exists(yaml_path):
        raise FileNotFoundError(f"❌ Không tìm thấy file danh sách mã tại: {yaml_path}")
        
    with open(yaml_path, 'r', encoding='utf-8') as f:
        data = yaml.safe_load(f)
        
    all_tickers = []
    for key, value in data.items():
        # Bỏ qua phần khai báo sàn chung
        if key == "exchanges":
            continue
        # Gom tất cả các mã trong các ngành
        if isinstance(value, list):
            all_tickers.extend(value)
            
    # Loại bỏ trùng lặp nếu có và sắp xếp theo bảng chữ cái A-Z
    return sorted(list(set(all_tickers)))