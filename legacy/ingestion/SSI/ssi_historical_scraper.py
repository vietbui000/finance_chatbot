import os
import sys
import io
import json
import time
import logging
import requests
from datetime import datetime, timedelta
import concurrent.futures
import yaml  
from dotenv import load_dotenv
from minio import Minio  

# =====================================================================
# ĐỒNG BỘ ĐƯỜNG DẪN HỆ THỐNG
# =====================================================================
current_dir = os.path.dirname(os.path.abspath(__file__))      
ingestion_dir = os.path.abspath(os.path.join(current_dir, "..")) 
project_root = os.path.abspath(os.path.join(ingestion_dir, ".."))  

if project_root not in sys.path:
    sys.path.append(project_root)

# Nạp chuẩn xác file .env từ thư mục gốc
load_dotenv(dotenv_path=os.path.join(project_root, ".env"))

# Cấu hình Logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(os.path.join(current_dir, "crawl_ssi_historical.log"), encoding="utf-8"),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)

class SSIHistoricalScraper:
    def __init__(self):
        self.url = "https://iboard-api.ssi.com.vn/statistics/company/ssmi/company-news"
        self.headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
            'Accept': 'application/json, text/plain, */*',
            'Origin': 'https://iboard.ssi.com.vn',
            'Referer': 'https://iboard.ssi.com.vn/'
        }
        # Quét lịch sử từ năm 2019 đến thời điểm hiện tại
        self.global_start_date = datetime.strptime("01/01/2019", "%d/%m/%Y")
        self.global_end_date = datetime.now()

        # =====================================================================
        # ĐỒNG BỘ KẾT NỐI MINIO VÀ CONFIG BUCKET
        # =====================================================================
        minio_endpoint = os.getenv("MINIO_ENDPOINT")
        minio_access_key = os.getenv("MINIO_ACCESS_KEY")
        minio_secret_key = os.getenv("MINIO_SECRET_KEY")
        
        # Đọc tên bucket từ file .env (data-raw)
        self.bucket_name = os.getenv("MINIO_BUCKET_RAW", "data-raw")
        
        secure_env = os.getenv("MINIO_SECURE", "False")
        is_secure = secure_env.lower() in ['true', '1', 'yes']

        try:
            self.minio_client = Minio(
                endpoint=minio_endpoint,
                access_key=minio_access_key,
                secret_key=minio_secret_key,
                secure=is_secure
            )
            if not self.minio_client.bucket_exists(self.bucket_name):
                self.minio_client.make_bucket(self.bucket_name)
                logger.info(f"📁 Đã tạo bucket tổng mới: '{self.bucket_name}'")
        except Exception as e:
            logger.error(f"❌ Kết nối thất bại tới MinIO Cluster ({minio_endpoint}): {e}")
            sys.exit(1)

    def get_object_name(self, ticker):
        """
        🎯 ĐỊNH NGHĨA ĐƯỜNG DẪN LƯU TRỮ CHUẨN:
        Đưa thư mục 'ssi' vào trong 'raw' và chia nhỏ thành các thư mục con theo {ticker}
        Ví dụ kết quả: raw/ssi/FPT/FPT_historical.json
        """
        return f"raw/ssi/{ticker}/{ticker}_historical.json"

    def check_if_ticker_exists_in_minio(self, ticker):
        """CƠ CHẾ CHỐNG MẤT ĐIỆN (CHECKPOINT RECOVERY)"""
        object_name = self.get_object_name(ticker)
        try:
            self.minio_client.stat_object(self.bucket_name, object_name)
            return True
        except Exception:
            return False

    def get_all_tickers(self):
        """
        📂 ĐỌC TỰ ĐỘNG FILE tickers.yaml TRONG THƯ MỤC CONFIG
        """
        # Định nghĩa các đường dẫn dựa theo cấu hình thực tế trong ảnh của bạn
        possible_paths = [
            os.path.join(project_root, "config", "tickers.yaml"),
            os.path.join(project_root, "config", "ticker.yaml"),
            os.path.join(ingestion_dir, "config", "tickers.yaml"),
            os.path.join(current_dir, "tickers.yaml")
        ]
        
        yaml_path = None
        for path in possible_paths:
            if os.path.exists(path):
                yaml_path = path
                break
                
        if not yaml_path:
            logger.error("❌ Không tìm thấy file cấu hình mã cổ phiếu (tickers.yaml)!")
            return []
            
        try:
            with open(yaml_path, "r", encoding="utf-8") as f:
                config_data = yaml.safe_load(f)
                
            if not config_data:
                logger.error(f"❌ File cấu hình {yaml_path} trống!")
                return []
                
            raw_tickers = []
            if isinstance(config_data, list):
                raw_tickers = config_data
            elif isinstance(config_data, dict):
                # Phẳng hóa dữ liệu từ các sàn HOSE, HNX, UPCOM đổ chung vào list
                for key, value in config_data.items():
                    if isinstance(value, list):
                        raw_tickers.extend(value)

            # Làm sạch chuỗi dữ liệu đầu vào
            valid_tickers = [str(t).upper().strip() for t in raw_tickers if t and len(str(t).strip()) == 3]
            valid_tickers = list(set(valid_tickers)) 
            valid_tickers.sort() 
            
            logger.info(f"✅ Đã nạp thành công {len(valid_tickers)} mã từ file cấu hình hệ thống: {yaml_path}")
            return valid_tickers

        except Exception as e:
            logger.error(f"❌ Lỗi khi bóc tách dữ liệu từ file YAML: {e}")
            return []

    def crawl_ticker_history(self, ticker):
        all_ticker_articles = []
        current_start = self.global_start_date
        
        while current_start < self.global_end_date:
            current_end = current_start + timedelta(days=60)
            if current_end > self.global_end_date:
                current_end = self.global_end_date
                
            from_date_str = current_start.strftime("%d/%m/%Y")
            to_date_str = current_end.strftime("%d/%m/%Y")
            
            current_page = 1
            while True:
                params = {
                    "symbol": ticker,
                    "page": current_page,
                    "pageSize": 10,
                    "fromDate": from_date_str,
                    "toDate": to_date_str,
                    "language": "vi"
                }
                
                try:
                    resp = requests.get(self.url, params=params, headers=self.headers, timeout=15)
                    if resp.status_code == 200:
                        data_json = resp.json()
                        articles_list = data_json.get("data", []) or data_json.get("result", {}).get("data", [])
                        
                        if not articles_list or len(articles_list) == 0:
                            break
                            
                        all_ticker_articles.extend(articles_list)
                        current_page += 1
                        time.sleep(1.0) # Tránh gửi request dồn dập
                    elif resp.status_code == 400:
                        break
                    else:
                        break
                except Exception:
                    break
            
            current_start = current_end + timedelta(days=1)
            time.sleep(1.5)
            
        return all_ticker_articles

    def save_data_to_minio(self, ticker, data):
        """Đẩy trực tiếp dữ liệu vào cấu trúc raw/ssi/{ticker}/ thông qua RAM Bộ nhớ"""
        object_name = self.get_object_name(ticker)
        try:
            json_str = json.dumps(data, ensure_ascii=False, indent=4)
            json_bytes = json_str.encode('utf-8')
            data_stream = io.BytesIO(json_bytes)
            
            self.minio_client.put_object(
                bucket_name=self.bucket_name,
                object_name=object_name,
                data=data_stream,
                length=len(json_bytes),
                content_type="application/json"
            )
        except Exception as e:
            logger.error(f"❌ Lỗi khi tải object {object_name} lên hệ thống lưu trữ: {e}")


# =====================================================================
# KHỞI CHẠY ĐA LUỒNG PIPELINE
# =====================================================================
def worker_process_ticker(scraper, ticker, idx, total_tickers):
    if scraper.check_if_ticker_exists_in_minio(ticker):
        logger.info(f"[{idx}/{total_tickers}] ⏩ BỎ QUA MÃ: {ticker} (Đã tồn tại cấu trúc thư mục sạch trong raw/ssi/).")
        return

    logger.info(f"[{idx}/{total_tickers}] ⚡ KÍCH HOẠT: Tiến hành quét tin lịch sử mã: {ticker}...")
    
    news_data = scraper.crawl_ticker_history(ticker)
    if news_data:
        scraper.save_data_to_minio(ticker, news_data)
        logger.info(f"   └── ✅ THÀNH CÔNG [{ticker}]: Đã tải {len(news_data)} tin lên vị trí -> {scraper.bucket_name}/{scraper.get_object_name(ticker)}")
    else:
        logger.info(f"   └── 📦 Mã {ticker} không phát sinh dữ liệu bài báo lịch sử.")

def main():
    scraper = SSIHistoricalScraper()
    logger.info("=== KÍCH HOẠT PIPELINE SSI HISTORICAL (ĐỒNG BỘ ĐƯỜNG DẪN THƯ MỤC CON) ===")
    
    tickers = scraper.get_all_tickers()
    if not tickers:
        logger.error("❌ Không tìm thấy danh sách mã cổ phiếu đầu vào.")
        return

    total_tickers = len(tickers)
    
    # Giữ ở mức 4 luồng song song để ghi trực tiếp dữ liệu lên cụm lưu trữ MinIO của bạn
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        futures = [
            executor.submit(worker_process_ticker, scraper, ticker, idx, total_tickers)
            for idx, ticker in enumerate(tickers, start=1)
        ]
        concurrent.futures.wait(futures)

    logger.info("====================================================")
    logger.info(f"🎉 PIPELINE HOÀN THÀNH XUẤT SẮC! Kiểm tra lại cấu trúc tại: '{scraper.bucket_name}/raw/ssi/'")
    logger.info("====================================================")

if __name__ == "__main__":
    main()