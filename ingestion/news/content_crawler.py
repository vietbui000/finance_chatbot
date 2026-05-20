import os
import io
import json
import time
import logging
import requests
from bs4 import BeautifulSoup
from datetime import datetime
from utils.minio import minio_client

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler("content_crawl.log", encoding="utf-8"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger("ContentKeywordCrawler")

BUCKET_RAW = "vnstock-data"
PREFIX_INPUT = "raw2/news"
PREFIX_OUTPUT = "raw2/news_content"
CHECKPOINT_FILE = "checkpoint_content.json"

FINANCIAL_KEYWORDS = [
    "doanh thu", "lợi nhuận", "cổ tức", "doanh số", "tăng trưởng", 
    "thua lỗ", "phát hành", "trái phiếu", "cổ phiếu", "sáp nhập", 
    "đầu tư", "vốn điều lệ", "họp đhcđ", "báo cáo tài chính", "bctc",
    "kinh doanh", "ký kết", "hợp đồng", "vượt kế hoạch", "giảm sàn", "tăng trần",
    "doanh nghiệp", "thị phần", "tài sản", "nợ", "dòng tiền"
]

class CafeFContentKeywordCrawler:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36',
            'Referer': 'https://cafef.vn/',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            'Accept-Language': 'vi,en-US;q=0.9,en;q=0.8'
        })

    def load_checkpoint(self) -> dict:
        if os.path.exists(CHECKPOINT_FILE):
            try:
                with open(CHECKPOINT_FILE, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"Loi doc file checkpoint: {e}.")
        return {"completed_tickers": []}

    def save_checkpoint(self, completed_tickers: list):
        checkpoint_data = {
            "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "completed_tickers": completed_tickers
        }
        with open(CHECKPOINT_FILE, 'w', encoding='utf-8') as f:
            json.dump(checkpoint_data, f, ensure_ascii=False, indent=4)

    def extract_keyword_sentences(self, url: str) -> str:
        try:
            if not url.startswith('http'):
                url = f"https://cafef.vn{url}"

            resp = self.session.get(url, timeout=12)
            resp.raise_for_status()
            
            soup = BeautifulSoup(resp.text, 'html.parser')
            content_div = soup.find('div', class_='detail-content') or \
                          soup.find('div', class_='contentdetail') or \
                          soup.find('span', id='ContentPlaceHolder1_divContent')
            
            paragraphs = []
            if content_div:
                for s in content_div(['script', 'style', 'div.link-content-footer', 'iframe']):
                    s.extract()
                paragraphs = content_div.find_all(['p', 'div'])
            else:
                paragraphs = soup.find_all('p')
            
            relevant_sentences = []
            for p in paragraphs:
                p_text = p.text.strip()
                if not p_text:
                    continue
                p_text_lower = p_text.lower()
                if any(keyword in p_text_lower for keyword in FINANCIAL_KEYWORDS):
                    if p_text not in relevant_sentences:
                        relevant_sentences.append(p_text)
            
            if relevant_sentences:
                return " ".join(relevant_sentences)
            return ""
            
        except Exception as e:
            logger.error(f"      Loi boc chu tai link [{url}]: {e}")
            return ""

    def process_ticker(self, ticker: str) -> bool:
        object_input = f"{PREFIX_INPUT}/{ticker}/historical_archive.json"
        object_output = f"{PREFIX_OUTPUT}/{ticker}/historical_with_content.json"
        
        try:
            response = minio_client.get_object(BUCKET_RAW, object_input)
            articles = json.loads(response.read().decode('utf-8'))
        except Exception as e:
            logger.warning(f"Chua co file muc luc ma {ticker} trên MinIO ({e}). Bỏ qua.")
            return False

        if not articles:
            return True

        logger.info(f"Ma {ticker}: Phat hien {len(articles)} bai bao can quét...")
        enriched_articles = []
        skipped_count = 0

        for idx, article in enumerate(articles, start=1):
            url = article.get("link")
            title = article.get("title", "")
            logger.info(f"   -> [{idx}/{len(articles)}] Dang xu ly: {title[:30]}...")
            
            keyword_content = self.extract_keyword_sentences(url)
            time.sleep(1.2)
            
            if not keyword_content:
                skipped_count += 1
                continue
                
            article["full_text"] = keyword_content
            enriched_articles.append(article)

        if not enriched_articles:
            return True

        try:
            json_bytes = json.dumps(enriched_articles, ensure_ascii=False, indent=4).encode('utf-8')
            minio_client.put_object(
                bucket_name=BUCKET_RAW,
                object_name=object_output,
                data=io.BytesIO(json_bytes),
                length=len(json_bytes),
                content_type="application/json"
            )
            logger.info(f"MinIO -> Da luu {len(enriched_articles)} bai tinh khiet cho {ticker}!")
            return True
        except Exception as e:
            logger.error(f"Khong the day file thanh pham cua {ticker} len MinIO: {e}")
            return False

def main():
    logger.info("START CONTENT CRAWLER ENGINE")
    try:
        raw_tickers = []
        objects = minio_client.list_objects(BUCKET_RAW, prefix=f"{PREFIX_INPUT}/", recursive=False)
        for obj in objects:
            parts = obj.object_name.strip("/").split("/")
            if len(parts) >= 3:
                raw_tickers.append(parts[2])
    except Exception as e:
        logger.error(f"Khong lay duoc danh sach ma tu MinIO: {e}")
        return

    clean_tickers = [str(t).upper().strip() for t in raw_tickers if len(str(t).strip()) == 3 and str(t).strip().isalpha()]
    clean_tickers = sorted(list(set(clean_tickers)))

    crawler = CafeFContentKeywordCrawler()
    checkpoint = crawler.load_checkpoint()
    completed_tickers = checkpoint["completed_tickers"]

    tickers_to_run = [t for t in clean_tickers if t not in completed_tickers]
    total_jobs = len(tickers_to_run)

    if total_jobs == 0:
        logger.info("Tat ca cac ma da duoc quet day du!")
        return

    for idx, ticker in enumerate(tickers_to_run, start=1):
        logger.info(f"Xuly ma [{idx}/{total_jobs}]: {ticker}")
        success = crawler.process_ticker(ticker)
        if success:
            completed_tickers.append(ticker)
            crawler.save_checkpoint(completed_tickers)
        time.sleep(1.5)

if __name__ == "__main__":
    main()