import os
import io
import json
import time
import logging
import requests
from datetime import datetime
from dotenv import load_dotenv

# 🎯 ÉP BUỘC ĐỌC FILE .ENV THEO ĐƯỜNG DẪN TUYỆT ĐỐI CỦA PROJECT ĐỂ THÔNG KẾT NỐI MINIO
from pathlib import Path
base_path = Path(__file__).resolve().parent  # Tìm vị trí của chính thư mục news_cafeF
env_path = base_path / '.env'               # Chỉ định file .env nằm ngay trong news_cafeF

if env_path.exists():
    load_dotenv(dotenv_path=env_path)
    print("✅ Đã nạp thành công file .env từ thư mục news_cafeF!")
else:
    root_env_path = base_path.parent.parent / '.env'
    load_dotenv(dotenv_path=root_env_path)
    print("✅ Đã nạp thành công file .env từ thư mục gốc Project!")

# =====================================================================
# CẤU HÌNH HỆ THỐNG LOGGING - GHI SONG SÁNG RA MÀN HÌNH VÀ FILE .LOG
# =====================================================================
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler("crawl_all_tickers.log", encoding="utf-8"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger("CafeF_Optimized_Engine")

# 🎯 ĐÃ ĐỒNG BỘ: Đọc trực tiếp từ file .env để tránh lệch pha tên Bucket giữa các file
BUCKET_RAW = os.getenv("MINIO_BUCKET_RAW", "data-raw")
PREFIX_NEWS = os.getenv("MINIO_NEWS_HISTORICAL_PREFIX", "raw2/news/historical")
CUTOFF_YEAR = 2010

class CafeFHistoricalScraper:
    def __init__(self):
        self.session = requests.Session()
        # 👑 BỘ HEADER GIẢ LẬP CR-148 XỊN CHỐNG BLOCK IP TRÊN MÁY CÁ NHÂN
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36',
            'Accept': 'application/json, text/javascript, */*; q=0.01',
            'Accept-Language': 'vi,en-US;q=0.9,en;q=0.8',
            'Accept-Encoding': 'gzip, deflate, br, zstd',
            'X-Requested-With': 'XMLHttpRequest',
            'Connection': 'keep-alive',
            'Host': 'cafef.vn',
            'Sec-Ch-Ua': '"Chromium";v="148", "Google Chrome";v="148", "Not/A)Brand";v="99"',
            'Sec-Ch-Ua-Mobile': '?0',
            'Sec-Ch-Ua-Platform': '"Windows"',
            'Sec-Fetch-Dest': 'empty',
            'Sec-Fetch-Mode': 'cors',
            'Sec-Fetch-Site': 'same-origin'
        })

    def crawl_ticker_history(self, ticker: str) -> list:
        """Cào danh sách link mục lục bài viết lịch sử của từng mã cổ phiếu"""
        all_articles = []
        page = 1
        ticker_lower = str(ticker).lower().strip()
        ticker_upper = ticker.upper()
        
        self.session.headers.update({
            'Referer': f'https://cafef.vn/du-lieu/tin-doanh-nghiep/{ticker_lower}/event.chn'
        })
        
        NEWS_KEYWORDS = [
            "doanh thu", "lợi nhuận", "cổ tức", "tăng trưởng", "báo cáo", "bctc", 
            "kinh doanh", "cổ phiếu", "phát hành", "trái phiếu", "đại hội", "đhcđ",
            "ký kết", "hợp đồng", "đầu tư", "vốn", "thua lỗ", "ước đạt", "kế hoạch"
        ]
        
        last_page_first_title = ""
        
        while True:
            if page > 150:
                logger.info(f"    🛑 Đã chạm mốc tối đa 150 trang cho mã {ticker_upper}. Dừng cào!")
                break
                
            url = "https://cafef.vn/api/getListNewestTop.chn"
            params = {
                "chn": ticker_lower,
                "pageIndex": page,
                "pageSize": 20
            }
            
            try:
                resp = self.session.get(url, params=params, timeout=10)
                if resp.status_code != 200: 
                    break
                    
                items = resp.json()
                if not items or not isinstance(items, list) or len(items) == 0: 
                    break
                
                current_first_title = items[0].get('Title', '')
                if current_first_title == last_page_first_title:
                    break
                last_page_first_title = current_first_title
                
                page_articles = []
                stop_triggered = False
                
                for item in items:
                    title = item.get('Title', '').strip()
                    link = item.get('Url', '').strip()
                    date_str = item.get('PublishDate', item.get('CreateDate', ''))
                    
                    if date_str:
                        try:
                            year = int(date_str.split('/')[-1].split(' ')[0])
                            if year < CUTOFF_YEAR:
                                stop_triggered = True
                                break
                        except: 
                            pass
                    
                    if title and link:
                        title_lower = title.lower()
                        
                        if link.startswith('http') and 'cafef.vn' not in link:
                            continue
                            
                        if not any(kw in title_lower for kw in NEWS_KEYWORDS):
                            continue
                        
                        page_articles.append({
                            "ticker": ticker_upper,
                            "title": title,
                            "link": f"https://cafef.vn{link}" if not link.startswith('http') else link,
                            "publish_date": date_str
                        })
                        
                if page_articles: 
                    all_articles.extend(page_articles)
                    logger.info(f"    🎉 [Thành Công] Trang {page}: Thu hoạch + lọc sạch được {len(page_articles)}/20 bài cho {ticker_upper}.")
                    
                if stop_triggered or len(items) < 20: 
                    break
                    
                page += 1
                time.sleep(0.4)
                
            except Exception as e: 
                logger.error(f"❌ Lỗi xử lý tại trang {page} của mã {ticker_upper}: {e}")
                break
                
        return all_articles

    def save_data(self, ticker: str, data: list):
        """Ưu tiên đẩy file lên MinIO, nếu lỗi mạng sẽ tự backup lưu local"""
        if not data: 
            return
        
        ticker_upper = ticker.upper()
        
        try:
            from utils.minio import minio_client
            # File sẽ nằm chính xác tại tủ hồ sơ: data-raw / raw2/news/historical/FPT/historical_archive.json
            object_name = f"{PREFIX_NEWS}/{ticker_upper}/historical_archive.json"
            json_bytes = json.dumps(data, ensure_ascii=False, indent=4).encode('utf-8')
            minio_client.put_object(
                bucket_name=BUCKET_RAW,
                object_name=object_name,
                data=io.BytesIO(json_bytes),
                length=len(json_bytes),
                content_type="application/json"
            )
            logger.info(f"💾 [MinIO -> RAW2] Đã tạo kho nguyên liệu đầu vào với {len(data)} bài viết của mã {ticker_upper}!")
            return
        except Exception as e:
            logger.error(f"⚠️ Thất bại khi đẩy lên MinIO ({e}). Đang chuyển hướng lưu Local dự phòng...")
            
        output_dir = f"./output_news/{ticker_upper}"
        os.makedirs(output_dir, exist_ok=True)
        file_path = f"{output_dir}/historical_archive.json"
        
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
        logger.info(f"💾 [Local] -> Đã lưu tạm {len(data)} bài của {ticker_upper} vào ổ đĩa local.")

def main():
    scraper = CafeFHistoricalScraper()
    logger.info("🚜 KÍCH HOẠT CỖ XE LU CÀO LINK LỊCH SỬ SẠCH - CHỈ ĐỊNH MÃ FPT 🚜")
    
    all_tickers = ["FPT"]
    total_tickers = len(all_tickers)
    
    for idx, ticker in enumerate(all_tickers, start=1):
        logger.info(f"🔄 [{idx}/{total_tickers}] Đang càn quét mã: {ticker.upper()}...")
        
        start_time = time.time()
        news_data = scraper.crawl_ticker_history(ticker)
        
        if news_data:
            scraper.save_data(ticker, news_data)
            duration = round(time.time() - start_time, 2)
            logger.info(f"   🎉 Hoàn thành {ticker.upper()} - Thu hoạch {len(news_data)} bài viết trong {duration}s.")
        else:
            logger.info(f"   ℹ️ Mã {ticker.upper()} rỗng hoặc không chứa từ khóa tài chính nào.")

    logger.info("🏁 CHIẾN DỊCH VÉT SẠCH MỤC LỤC LINK FPT HOÀN THÀNH MỸ MÃN!")

if __name__ == "__main__":
    main()