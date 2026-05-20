import os
import io
import json
import time
import logging
import requests
from datetime import datetime

# =====================================================================
# CẤU HÌNH HỆ THỐNG LOGGING - GHI SONG SONG RA MÀN HÌNH VÀ FILE .LOG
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

BUCKET_RAW = "vnstock-data"
PREFIX_NEWS = "raw2/news"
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

    def get_all_tickers(self) -> list:
        """Lấy toàn bộ danh sách mã chứng khoán đang niêm yết"""
        try:
            from vnstock import listing_companies
            df = listing_companies()
            tickers = df['ticker'].tolist()
            logger.info(f"📊 Lấy thành công {len(tickers)} mã chứng khoán từ vnstock!")
            return tickers
        except Exception as e:
            logger.warning(f"⚠️ Không gọi được thư viện vnstock ({e}). Sử dụng danh sách mã dự phòng.")
            return ["AAA", "FPT", "VNM", "ACB", "HPG", "SSI", "VHM", "VIC", "TCB"]

    def crawl_ticker_history(self, ticker: str) -> list:
        """Cào danh sách link mục lục bài viết lịch sử của từng mã cổ phiếu"""
        all_articles = []
        page = 1
        ticker_lower = str(ticker).lower().strip()
        ticker_upper = ticker.upper()
        
        # Cập nhật Referer động theo đúng cấu trúc của CafeF
        self.session.headers.update({
            'Referer': f'https://cafef.vn/du-lieu/tin-doanh-nghiep/{ticker_lower}/event.chn'
        })
        
        # 🎯 BỘ TỪ KHÓA LỌC TIÊU ĐỀ (Chỉ giữ bài liên quan trực tiếp đến hoạt động doanh nghiệp)
        NEWS_KEYWORDS = [
            "doanh thu", "lợi nhuận", "cổ tức", "tăng trưởng", "báo cáo", "bctc", 
            "kinh doanh", "cổ phiếu", "phát hành", "trái phiếu", "đại hội", "đhcđ",
            "ký kết", "hợp đồng", "đầu tư", "vốn", "thua lỗ", "ước đạt", "kế hoạch"
        ]
        
        last_page_first_title = ""
        
        while True:
            # 🛑 VAN AN TOÀN GIỚI HẠN CỨNG: Chống kẹt vòng lặp vô hạn ở các mã lớn
            if page > 150:
                logger.info(f"   🛑 Đã chạm mốc tối đa 150 trang cho mã {ticker_upper}. Dừng cào!")
                break
                
            url = "https://cafef.vn/api/getListNewestTop.chn"
            params = {
                "chn": ticker_lower,
                "pageIndex": page,
                "pageSize": 20
            }
            
            try:
                # Cấu hình timeout chặt chẽ để tránh bị treo khi nghẽn mạng
                resp = self.session.get(url, params=params, timeout=10)
                if resp.status_code != 200: 
                    break
                    
                items = resp.json()
                if not items or not isinstance(items, list) or len(items) == 0: 
                    break
                
                # CHỐNG VÒNG LẶP VÔ HẠN: Nếu tiêu đề bài đầu tiên của trang này giống hệt trang trước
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
                    
                    # Kiểm tra giới hạn năm quá khứ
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
                        
                        # 🚫 BỘ LỌC 1: Loại bỏ link rác trỏ sang các báo quảng cáo ngoài hệ thống CafeF
                        if link.startswith('http') and 'cafef.vn' not in link:
                            continue
                            
                        # 🚫 BỘ LỌC 2: Kiểm tra từ khóa tiêu đề (Chỉ lấy tin sạch)
                        if not any(kw in title_lower for kw in NEWS_KEYWORDS):
                            continue
                        
                        # Đạt chuẩn -> Đưa vào danh sách
                        page_articles.append({
                            "ticker": ticker_upper,
                            "title": title,
                            "link": f"https://cafef.vn{link}" if not link.startswith('http') else link,
                            "publish_date": date_str
                        })
                        
                if page_articles: 
                    all_articles.extend(page_articles)
                    logger.info(f"   🎉 [Thành Công] Trang {page}: Thu hoạch + lọc sạch được {len(page_articles)}/20 bài cho {ticker_upper}.")
                    
                if stop_triggered or len(items) < 20: 
                    break
                    
                page += 1
                time.sleep(0.4) # Giãn cách nhẹ nhàng tránh overload hệ thống
                
            except Exception as e: 
                logger.error(f"❌ Lỗi xử lý tại trang {page} của mã {ticker_upper}: {e}")
                break
                
        return all_articles

    def save_data(self, ticker: str, data: list):
        """Ưu tiên đẩy file lên MinIO, nếu lỗi mạng sẽ tự backup lưu local"""
        if not data: 
            return
        
        ticker_upper = ticker.upper()
        
        # 1. Chiến lược chính: Bắn thẳng lên MinIO của công ty
        try:
            from utils.minio import minio_client
            object_name = f"{PREFIX_NEWS}/{ticker_upper}/historical_archive.json"
            json_bytes = json.dumps(data, ensure_ascii=False, indent=4).encode('utf-8')
            minio_client.put_object(
                bucket_name=BUCKET_RAW,
                object_name=object_name,
                data=io.BytesIO(json_bytes),
                length=len(json_bytes),
                content_type="application/json"
            )
            logger.info(f"💾 [MinIO] -> Đã lưu kho {len(data)} bài viết SẠCH của mã {ticker_upper}!")
            return
        except Exception:
            pass
            
        # 2. Chiến lược dự phòng: Tự động lưu file JSON cục bộ nếu mạng local không thông tới MinIO
        output_dir = f"./output_news/{ticker_upper}"
        os.makedirs(output_dir, exist_ok=True)
        file_path = f"{output_dir}/historical_archive.json"
        
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)
        logger.info(f"💾 [Local] -> Do chưa thông mạng MinIO, đã lưu tạm {len(data)} bài của {ticker_upper} vào ổ đĩa local.")

def main():
    scraper = CafeFHistoricalScraper()
    logger.info("🚜 KÍCH HOẠT CỖ XE LU CÀO LINK LỊCH SỬ SẠCH TOÀN THỊ TRƯỜNG 🚜")
    
    all_tickers = scraper.get_all_tickers()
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
            
        # Nghỉ nhẹ 1 giây giữa các doanh nghiệp để giữ IP mạng nhà luôn an toàn
        time.sleep(1.0)

    logger.info("🏁 CHIẾN DỊCH VÉT SẠCH MỤC LỤC LINK HOÀN THÀNH MỸ MÃN!")

if __name__ == "__main__":
    main()