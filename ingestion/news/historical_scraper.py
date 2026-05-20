import os
import io
import json
import time
import logging
import requests
import re
from bs4 import BeautifulSoup

# =====================================================================
# CẤU HÌNH HỆ THỐNG LOGGING CHUẨN
# =====================================================================
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler("crawl_all_tickers.log", encoding="utf-8"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger("CafeF_Web_Scraper_Engine")

BUCKET_RAW = "vnstock-data"
PREFIX_NEWS = "raw2/news"
CUTOFF_YEAR = 2010

class CafeFHistoricalScraper:
    def __init__(self):
        self.session = requests.Session()
        # Giả lập trình duyệt sạch chống tường lửa ngăn chặn truy cập nhóm tin tức
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            'Accept-Language': 'vi,en-US;q=0.9,en;q=0.8',
            'Connection': 'keep-alive'
        })

    def get_all_tickers(self) -> list:
        """Lấy toàn bộ danh sách mã từ vnstock hoặc danh sách dự phòng"""
        try:
            from vnstock import listing_companies
            df = listing_companies()
            tickers = df['ticker'].tolist()
            clean_tickers = sorted(list(set([str(t).upper().strip() for t in tickers if len(str(t).strip()) == 3 and str(t).strip().isalpha()])))
            if clean_tickers:
                logger.info(f" Lay thanh cong {len(clean_tickers)} ma tu vnstock!")
                return clean_tickers
        except Exception as e:
            logger.warning(f" Khong goi duoc thu vien vnstock ({e}). Sử dung danh sach mac dinh.")
        
        return ["AAA", "FPT", "VNM", "ACB", "HPG", "SSI", "VHM", "VIC", "TCB"]

    def crawl_ticker_history(self, ticker: str) -> list:
        """Cào danh sách link mục lục bài viết từ trang giao diện HTML công khai"""
        all_articles = []
        page = 1
        ticker_upper = ticker.upper().strip()
        last_page_links = set()
        
        while True:
            if page > 50:  # Giới hạn an toàn 50 trang (~1000 bài viết cổ xưa nhất)
                break
                
            # ĐƯỜNG DẪN WEB CÔNG KHAI ĐẢM BẢO LUÔN CÓ DỮ LIỆU
            url = f"https://s.cafef.vn/tin-doanh-nghiep/{ticker_upper}/trang-{page}.chn"
            
            try:
                resp = self.session.get(url, timeout=12)
                if resp.status_code != 200 or not resp.text.strip(): 
                    break
                
                soup = BeautifulSoup(resp.text, 'html.parser')
                li_tags = soup.find_all('li')
                
                if not li_tags:
                    break
                
                page_articles = []
                stop_triggered = False
                
                for li in li_tags:
                    a_tag = li.find('a')
                    if not a_tag:
                        continue
                        
                    link = a_tag.get('href', '').strip()
                    title = a_tag.get('title', '').strip() or a_tag.text.strip()
                    
                    if not link or not title or len(title) < 10:
                        continue
                        
                    # Sử dụng Regex bóc tách chuỗi ngày tháng dạng DD/MM/YYYY từ text của thẻ li
                    date_match = re.search(r'\d{2}/\d{2}/\d{4}', li.text)
                    if not date_match:
                        continue
                    
                    date_str = date_match.group(0)
                    
                    # Kiểm tra năm xuất bản để ngắt tiến trình thu thập tin quá cũ
                    try:
                        year = int(date_str.split('/')[-1])
                        if year < CUTOFF_YEAR:
                            stop_triggered = True
                            continue
                    except:
                        pass
                    
                    # Chuẩn hóa link bài viết tuyệt đối giúp bot cào ruột chạy mượt
                    full_link = link
                    if link.startswith('/'):
                        full_link = f"https://s.cafef.vn{link}"
                    elif not link.startswith('http'):
                        full_link = f"https://cafef.vn{link}"
                        
                    page_articles.append({
                        "ticker": ticker_upper,
                        "title": title,
                        "link": full_link,
                        "publish_date": date_str
                    })
                
                if not page_articles:
                    break
                    
                # Thuật toán chống lặp trang (Khi hết bài, CafeF giữ nguyên trang cuối)
                current_links = set([art['link'] for art in page_articles])
                if current_links.issubset(last_page_links):
                    break
                last_page_links = current_links
                
                # Loại bỏ trùng lặp nội bộ trong cùng 1 trang
                unique_articles = []
                seen = set()
                for art in page_articles:
                    if art['link'] not in seen:
                        seen.add(art['link'])
                        unique_articles.append(art)
                        
                all_articles.extend(unique_articles)
                logger.info(f"   [OK] Trang {page}: Thu hoach {len(unique_articles)} bai cho ma {ticker_upper}.")
                
                if stop_triggered or len(unique_articles) < 5:
                    break
                    
                page += 1
                time.sleep(0.5)  # Giãn cách nhẹ nhàng tránh quá tải kết nối
                
            except Exception as e: 
                logger.error(f"Loi tai trang {page} cua ma {ticker_upper}: {e}")
                break
                
        return all_articles

    def save_data(self, ticker: str, data: list):
        """Đẩy dữ liệu lên kho chứa MinIO hoặc sao lưu Local phòng hờ"""
        if not data: 
            return
        
        ticker_upper = ticker.upper().strip()
        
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
            logger.info(f" MinIO -> Da cap nhat ghi de {len(data)} bai viet cho ma {ticker_upper}!")
            return
        except Exception as e:
            logger.error(f"Loi ket noi MinIO cua ma {ticker_upper}: {e}. Chuyen huong luu Local.")
            
        output_dir = f"./output_news/{ticker_upper}"
        os.makedirs(output_dir, exist_ok=True)
        file_path = f"{output_dir}/historical_archive.json"
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=4)

def main():
    scraper = CafeFHistoricalScraper()
    logger.info("KICH HOAT HE THONG CAO MUC LUC KHO TIN CAFEF QUA WEB HTML")
    
    all_tickers = scraper.get_all_tickers()
    total_tickers = len(all_tickers)
    
    for idx, ticker in enumerate(all_tickers, start=1):
        logger.info(f"[{idx}/{total_tickers}] Dang cao tin ma: {ticker.upper()}...")
        
        start_time = time.time()
        news_data = scraper.crawl_ticker_history(ticker)
        
        if news_data:
            scraper.save_data(ticker, news_data)
            duration = round(time.time() - start_time, 2)
            logger.info(f"   Hoan thanh {ticker.upper()} - Lay duoc {len(news_data)} bai trong {duration}s.")
        else:
            logger.info(f"   Ma {ticker.upper()} thuc su khong co bai viet nao.")
            
        time.sleep(1.0)

if __name__ == "__main__":
    main()