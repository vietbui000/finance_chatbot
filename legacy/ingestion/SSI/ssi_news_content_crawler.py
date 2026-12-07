import os
import sys
import io
import json
import time
import logging
import requests
import concurrent.futures
from bs4 import BeautifulSoup
import yaml
from dotenv import load_dotenv

# =====================================================================
# DỒN ĐƯỜNG DẪN HỆ THỐNG DỰA TRÊN CẤU TRÚC THỰC TẾ
# =====================================================================
current_dir = os.path.dirname(os.path.abspath(__file__))          # ingestion/SSI
ingestion_dir = os.path.abspath(os.path.join(current_dir, ".."))     # ingestion
project_root = os.path.abspath(os.path.join(ingestion_dir, ".."))      # FINANCE_CHATBOT

if project_root not in sys.path:
    sys.path.append(project_root)

# Nạp file .env từ thư mục gốc
env_path = os.path.join(project_root, ".env")
load_dotenv(dotenv_path=env_path)

# =====================================================================
# CẤU HÌNH LOGGING PIPELINE
# =====================================================================
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(os.path.join(current_dir, "extract_ssi_content.log"), encoding="utf-8"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger("SSI_Content_Extractor")

# Cấu hình phân khu MinIO từ file .env của bạn
BUCKET_RAW = os.getenv("MINIO_BUCKET_RAW", "data-raw")
PREFIX_NEWS = "raw/news_ssi"  # Sử dụng chung phân khu của bạn

class SSINewsContentCrawler:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
            'Accept': 'application/json, text/plain, */*'
        })
        
        self.minio_endpoint = os.getenv("MINIO_ENDPOINT")
        self.minio_access_key = os.getenv("MINIO_ACCESS_KEY")
        self.minio_secret_key = os.getenv("MINIO_SECRET_KEY")
        self.minio_secure = os.getenv("MINIO_SECURE", "False").lower() == "true"
        
        self.minio_client = None
        self._init_minio_client()

    def _init_minio_client(self):
        if not self.minio_endpoint or not self.minio_access_key:
            logger.warning("⚠️ Cấu hình MinIO trống. Hệ thống sẽ sử dụng Local làm nguồn chính.")
            return
        try:
            from minio import Minio
            self.minio_client = Minio(
                endpoint=self.minio_endpoint,
                access_key=self.minio_access_key,
                secret_key=self.minio_secret_key,
                secure=self.minio_secure
            )
            logger.info(f"🔌 Kết nối thành công đến MinIO tại: {self.minio_endpoint}")
        except Exception as e:
            logger.error(f"❌ Lỗi kết nối MinIO: {e}")

    def get_all_tickers(self) -> list:
        yaml_path = os.path.join(project_root, "config", "tickers.yaml")
        if not os.path.exists(yaml_path):
            logger.error(f"❌ Không tìm thấy tickers.yaml tại: {yaml_path}")
            return []
        try:
            with open(yaml_path, 'r', encoding='utf-8') as f:
                data = yaml.safe_load(f)
            all_tickers = set()
            for key, value in data.items():
                if key == 'exchanges' or not isinstance(value, list):
                    continue
                for ticker in value:
                    if isinstance(ticker, str) and ticker.strip():
                        all_tickers.add(ticker.strip().upper())
            return sorted(list(all_tickers))
        except Exception as e:
            logger.error(f"❌ Lỗi đọc file yaml: {e}")
            return []

    def check_file_exists(self, ticker: str) -> bool:
        """Kiểm tra xem file kết quả enriched_archive.json đã tồn tại hay chưa (Checkpoint)"""
        ticker_upper = ticker.upper()
        
        # 1. Kiểm tra trên MinIO trước
        if self.minio_client:
            try:
                object_name = f"{PREFIX_NEWS}/{ticker_upper}/enriched_archive.json"
                self.minio_client.stat_object(BUCKET_RAW, object_name)
                return True
            except Exception:
                pass # Nếu không thấy trên MinIO, kiểm tra tiếp dưới Local phòng hờ
                
        # 2. Kiểm tra dưới Local Backup
        local_path = os.path.join(current_dir, "output_ssi_news_enriched", ticker_upper, "enriched_archive.json")
        return os.path.exists(local_path)

    def load_historical_links(self, ticker: str) -> list:
        """Đọc file danh sách link gốc từ file historical_archive.json của bạn"""
        ticker_upper = ticker.upper()
        
        # 1. Thử đọc từ MinIO
        if self.minio_client:
            try:
                object_name = f"{PREFIX_NEWS}/{ticker_upper}/historical_archive.json"
                response = self.minio_client.get_object(BUCKET_RAW, object_name)
                data = json.loads(response.read().decode('utf-8'))
                logger.info(f"   ├── ☁️ [MinIO] -> Đọc danh sách gốc cho {ticker_upper}")
                return data
            except Exception:
                pass
                
        # 2. Dự phòng: Đọc từ thư mục Local của file cũ tạo ra
        local_path = os.path.join(current_dir, "output_ssi_news", ticker_upper, "historical_archive.json")
        if os.path.exists(local_path):
            try:
                with open(local_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                logger.info(f"   ├── 💾 [Local] -> Đọc danh sách gốc dự phòng cho {ticker_upper}")
                return data
            except Exception as e:
                logger.error(f"   └── Lỗi đọc file local cho {ticker_upper}: {e}")
                
        return []

    def _fetch_keywords_from_url(self, article: dict) -> dict:
        """Hàm xử lý của từng luồng (Worker): Truy cập link bài viết bóc tách SEO Keywords"""
        url = article.get("link", "").strip()
        
        # Gán sẵn giá trị mặc định để tránh lỗi cấu trúc JSON đầu ra
        article["keywords"] = []
        article["summary"] = ""
        
        if not url or url == "https://iboard.ssi.com.vn/":
            return article
            
        try:
            # Để timeout = 4 giây để giải phóng luồng nhanh nếu gặp link chết
            resp = self.session.get(url, timeout=4)
            if resp.status_code == 200:
                soup = BeautifulSoup(resp.text, 'html.parser')
                
                # Cách 1: Ưu tiên bóc tách thẻ Meta Keywords chuẩn SEO của tòa soạn báo
                meta_kw = soup.find("meta", attrs={"name": "keywords"}) or soup.find("meta", attrs={"property": "keywords"})
                if meta_kw and meta_kw.get("content"):
                    kw_str = meta_kw.get("content")
                    article["keywords"] = [k.strip().lower() for k in kw_str.split(",") if k.strip()]
                
                # Cách 2: Thu thập thêm Meta Description làm tóm tắt ngắn cho bài toán TF-IDF
                meta_desc = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
                if meta_desc and meta_desc.get("content"):
                    article["summary"] = meta_desc.get("content").strip()
                    
        except Exception:
            pass # Bỏ qua lỗi rớt mạng hoặc 404 để luồng khác tiếp tục chạy liên tục
            
        return article

    def extract_content_parallel(self, articles: list) -> list:
        """Quản lý đa luồng chạy song song để tối ưu hóa Network I/O mạng tại nhà"""
        if not articles:
            return []
            
        enriched_articles = []
        # Tối đa 12 luồng là vùng an toàn khi chạy mạng Local để không bị nhà mạng chặn
        max_workers = min(12, len(articles))
        
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(self._fetch_keywords_from_url, art) for art in articles]
            for future in concurrent.futures.as_completed(futures):
                enriched_articles.append(future.result())
                
        return enriched_articles

    def save_enriched_data(self, ticker: str, data: list):
        if not data: return
        ticker_upper = ticker.upper()
        
        # 1. Ghi lên MinIO dưới tên file mới
        if self.minio_client:
            try:
                object_name = f"{PREFIX_NEWS}/{ticker_upper}/enriched_archive.json"
                json_bytes = json.dumps(data, ensure_ascii=False, indent=4).encode('utf-8')
                
                self.minio_client.put_object(
                    bucket_name=BUCKET_RAW,
                    object_name=object_name,
                    data=io.BytesIO(json_bytes),
                    length=len(json_bytes),
                    content_type="application/json"
                )
                logger.info(f"   └── ☁️ [MinIO] -> Đã lưu file làm giàu thành công tại {PREFIX_NEWS}/{ticker_upper}/enriched_archive.json")
                return
            except Exception as e:
                logger.warning(f"   └── ⚠️ [MinIO Error] {e}. Chuyển hướng lưu local dự phòng...")
        
        # 2. Backup Local (Lưu vào thư mục riêng biệt tránh ghi đè file gốc của bạn)
        output_dir = os.path.join(current_dir, "output_ssi_news_enriched", ticker_upper)
        os.makedirs(output_dir, exist_ok=True)
        file_path = os.path.join(output_dir, "enriched_archive.json")
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
        logger.info(f"   └── 💾 [Local Backup] -> Đã lưu tại: {file_path}")

def main():
    crawler = SSINewsContentCrawler()
    logger.info("=== KÍCH HOẠT TIẾN TRÌNH CÀO NỘI DUNG TỪ KHÓA ĐA LUỒNG ===")
    
    tickers = crawler.get_all_tickers()
    if not tickers:
        logger.error("❌ Không lấy được danh sách mã chứng khoán từ config. Dừng tiến trình.")
        return

    for idx, ticker in enumerate(tickers, start=1):
        ticker_upper = ticker.upper()
        
        # ----------------------------------------------------
        # KIỂM TRA CHECKPOINT: NẾU ĐÃ CÓ FILE THÌ SẼ BỎ QUA (SKIP)
        # ----------------------------------------------------
        if crawler.check_file_exists(ticker_upper):
            logger.info(f"[{idx}/{len(tickers)}] ⏭️ Mã {ticker_upper} ĐÃ ĐƯỢC LÀM GIÀU TRƯỚC ĐÓ. BỎ QUA...")
            continue
        # ----------------------------------------------------

        logger.info(f"[{idx}/{len(tickers)}] Đang tiến hành làm giàu từ khóa cho mã: {ticker_upper}...")
        start_time = time.time()
        
        # Tải danh sách link thô từ file historical cũ của bạn
        historical_articles = crawler.load_historical_links(ticker_upper)
        
        if historical_articles:
            logger.info(f"   ├── Tìm thấy {len(historical_articles)} bài viết. Tiến hành cào đa luồng...")
            # Cào đồng thời 12 luồng lấy từ khóa siêu tốc
            enriched_data = crawler.extract_content_parallel(historical_articles)
            
            # Lưu lại dữ liệu đầy đủ (Title + Link + Keywords) thành file enriched_archive.json
            crawler.save_enriched_data(ticker_upper, enriched_data)
            logger.info(f"   └── Hoàn thành xử lý mã {ticker_upper} trong {round(time.time() - start_time, 2)} giây.")
        else:
            logger.info(f"   └── 📦 Không tìm thấy dữ liệu lịch sử thô cho mã {ticker_upper}.")
            
        time.sleep(0.1) # Nghỉ ngắn giữa các mã cổ phiếu để ổn định đường truyền mạng

if __name__ == "__main__":
    main()