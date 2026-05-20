import io
import json
import time
import logging
import requests
from datetime import datetime
from utils.minio import minio_client  # Import cấu hình kết nối MinIO của bạn

# Cấu hình Logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger("DailyScraper")

class CafeFScraper:
    def __init__(self):
        self.session = requests.Session()
        # 👑 BỘ HEADER GIẢ LẬP CR-148 ĐÃ ĐƯỢC CẬP NHẬT ĐỂ CHỐNG BỊ CHẶN HẰNG NGÀY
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
        
    def crawl_ticker(self, ticker, pages=1):
        articles = []
        ticker_lower = str(ticker).lower().strip()
        ticker_upper = ticker.upper()
        
        # Cập nhật Referer động chuẩn chỉnh theo từng mã để khớp chữ ký hệ thống
        self.session.headers.update({
            'Referer': f'https://cafef.vn/du-lieu/tin-doanh-nghiep/{ticker_lower}/event.chn'
        })
        
        for page in range(1, pages + 1):
            # Ép sang endpoint .chn mới tìm thấy từ tab Network
            url = "https://cafef.vn/api/getListNewestTop.chn"
            params = {
                "chn": ticker_lower,
                "pageIndex": page,
                "pageSize": 20
            }
            try:
                resp = self.session.get(url, params=params, timeout=12)
                if resp.status_code != 200:
                    logger.error(f"❌ Lỗi phản hồi mã {ticker_upper} trang {page}: {resp.status_code}")
                    continue
                
                items = resp.json()
                if not items or not isinstance(items, list):
                    break
                
                # Bóc tách dữ liệu JSON sạch của hệ thống mới
                for item in items:
                    title = item.get('Title', '').strip()
                    link = item.get('Url', '')
                    date_str = item.get('PublishDate', item.get('CreateDate', ''))
                    
                    if title and link:
                        articles.append({
                            "ticker": ticker_upper,
                            "title": title,
                            "link": f"https://cafef.vn{link}" if not link.startswith('http') else link,
                            "publish_date": date_str,
                            "source": "CafeF_Handler_API",
                            "crawled_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        })
                        
            except Exception as e:
                logger.error(f"❌ Lỗi xử lý dữ liệu mã {ticker_upper} trang {page}: {str(e)}")
            
            time.sleep(1) 
            
        return articles

    def run(self):
        logger.info("🚀 KHỞI ĐỘNG HỆ THỐNG CÀO TIN TỨC HẰNG NGÀY (DAILY DELTA SCANNER) 🚀")
        
        # Lấy danh sách mã an toàn bằng thư viện vnstock trực tiếp
        try:
            from vnstock import listing_companies
            df = listing_companies()
            raw_tickers = df['ticker'].tolist()
        except Exception as e:
            logger.error(f"🛑 Không lấy được danh sách mã qua vnstock: {e}")
            return

        clean_tickers = [
            ticker.upper().strip() for ticker in raw_tickers 
            if len(str(ticker).strip()) == 3 and str(ticker).strip().isalpha()
        ]
        
        logger.info(f"🎯 Sau khi lọc mã rác, còn lại {len(clean_tickers)} doanh nghiệp THẬT cần quét.")
        today = datetime.now().strftime("%Y%m%d")
        
        for idx, ticker in enumerate(clean_tickers, 1):
            logger.info(f"[{idx}/{len(clean_tickers)}] Kiểm tra mã {ticker}...")
            news_data = self.crawl_ticker(ticker, pages=1) # Hằng ngày chỉ cần lấy trang 1
            
            if news_data:
                logger.info(f"       ↳ 🎉 Thành công! Gom được {len(news_data)} tin tức mới.")
                filename = f"raw2/news/{ticker}/{today}.json"
                try:
                    json_bytes = json.dumps(news_data, ensure_ascii=False, indent=4).encode('utf-8')
                    minio_client.put_object(
                        bucket_name="vnstock-data",
                        object_name=filename,
                        data=io.BytesIO(json_bytes),
                        length=len(json_bytes),
                        content_type="application/json"
                    )
                    logger.info(f"       💾 [MinIO] Đã cất kho file tin hằng ngày: {filename}")
                except Exception as e:
                    logger.error(f"       ❌ Lỗi khi đẩy dữ liệu hằng ngày lên MinIO: {e}")
            else:
                logger.info(f"       ↳ Không có tin tức mới.")
                
            time.sleep(1.5)

if __name__ == "__main__":
    scraper = CafeFScraper()
    scraper.run()