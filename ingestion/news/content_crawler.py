import os
import io
import json
import time
import logging
import requests
from bs4 import BeautifulSoup
from datetime import datetime
from utils.minio import minio_client  # Đảm bảo đường import này chuẩn với dự án của bạn

# =====================================================================
# CẤU HÌNH HỆ THỐNG CÀO VÀ TRÍCH XUẤT CÂU THEO TỪ KHÓA (KEYWORD EXTRACTOR)
# =====================================================================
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
PREFIX_INPUT = "raw2/news"           # Thư mục chứa file link của mục lục lịch sử
PREFIX_OUTPUT = "raw2/news_content"  # Thư mục chứa file thành phẩm đã lọc chữ
CHECKPOINT_FILE = "checkpoint_content.json"

# 🎯 BỘ TỪ KHÓA TÀI CHÍNH CỐT LÕI (Chỉ giữ lại những câu chứa các từ này)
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
        # Bộ Header xịn giả lập Chrome 148 tránh bị chặn IP khi lướt link chi tiết trên Server
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36',
            'Referer': 'https://cafef.vn/',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            'Accept-Language': 'vi,en-US;q=0.9,en;q=0.8'
        })

    def load_checkpoint(self) -> dict:
        """Đọc tiến độ lưu từ file checkpoint"""
        if os.path.exists(CHECKPOINT_FILE):
            try:
                with open(CHECKPOINT_FILE, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"⚠️ Lỗi đọc file checkpoint nội dung: {e}.")
        return {"completed_tickers": []}

    def save_checkpoint(self, completed_tickers: list):
        """Ghi nhận danh sách mã đã xử lý xong xuôi"""
        checkpoint_data = {
            "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "completed_tickers": completed_tickers
        }
        with open(CHECKPOINT_FILE, 'w', encoding='utf-8') as f:
            json.dump(checkpoint_data, f, ensure_ascii=False, indent=4)

    def extract_keyword_sentences(self, url: str) -> str:
        """Chui vào chi tiết bài báo, bóc tách và lọc lấy những câu có chứa keyword"""
        try:
            if not url.startswith('http'):
                url = f"https://cafef.vn{url}"

            resp = self.session.get(url, timeout=12)
            resp.raise_for_status()
            
            soup = BeautifulSoup(resp.text, 'html.parser')
            # Tìm vùng chứa nội dung bài viết của CafeF
            content_div = soup.find('div', class_='detail-content') or \
                          soup.find('div', class_='contentdetail') or \
                          soup.find('span', id='ContentPlaceHolder1_divContent')
            
            paragraphs = []
            if content_div:
                # Xóa các thành phần rác (quảng cáo chèn ngang, link footer bài viết)
                for s in content_div(['script', 'style', 'div.link-content-footer', 'iframe']):
                    s.extract()
                paragraphs = content_div.find_all(['p', 'div'])
            else:
                paragraphs = soup.find_all('p')
            
            # 🎯 TIẾN HÀNH LỌC "SÁT THỦ" THEO TỪ KHÓA
            relevant_sentences = []
            for p in paragraphs:
                p_text = p.text.strip()
                if not p_text:
                    continue
                
                # Biến đổi text về dạng viết thường để so sánh không phân biệt HOA - thường
                p_text_lower = p_text.lower()
                
                # Kiểm tra: Chỉ lấy đoạn văn/câu văn nếu nó chứa ít nhất một từ khóa tài chính cốt lõi
                if any(keyword in p_text_lower for keyword in FINANCIAL_KEYWORDS):
                    if p_text not in relevant_sentences:
                        relevant_sentences.append(p_text)
            
            # Gộp các câu chất lượng lại với nhau ngăn cách bằng dấu cách
            if relevant_sentences:
                return " ".join(relevant_sentences)
            return "" 
            
        except Exception as e:
            logger.error(f"      ❌ Thất bại khi bóc chữ tại link [{url}]: {e}")
            return ""

    def process_ticker(self, ticker: str) -> bool:
        """Đọc file danh sách link mục lục từ MinIO, lọc nội dung rồi đẩy file tinh khiết lên lại"""
        object_input = f"{PREFIX_INPUT}/{ticker}/historical_archive.json"
        object_output = f"{PREFIX_OUTPUT}/{ticker}/historical_with_content.json"
        
        # 1. Tải file danh sách link mục lục từ MinIO về
        try:
            response = minio_client.get_object(BUCKET_RAW, object_input)
            articles = json.loads(response.read().decode('utf-8'))
        except Exception as e:
            logger.warning(f"⚠️ Chưa có file mục lục link của mã {ticker} trên MinIO ({e}). Bỏ qua.")
            return False

        if not articles:
            return True

        logger.info(f"🚀 Mã {ticker}: Phát hiện {len(articles)} bài báo cần quét từ khóa...")
        enriched_articles = []
        skipped_count = 0

        # 2. Quét qua từng bài viết
        for idx, article in enumerate(articles, start=1):
            url = article.get("link")
            title = article.get("title", "")
            
            logger.info(f"   -> [{idx}/{len(articles)}] Đang bóc tách: {title[:35]}...")
            
            # Thực hiện bóc câu chứa từ khóa
            keyword_content = self.extract_keyword_sentences(url)
            
            # Giữ khoảng cách an toàn 1.2 giây để tránh làm nghẽn Server CafeF và bị chặn IP
            time.sleep(1.2)
            
            if not keyword_content:
                skipped_count += 1
                continue
                
            # Đổ dữ liệu sạch vào trường full_text
            article["full_text"] = keyword_content
            enriched_articles.append(article)

        if not enriched_articles:
            logger.info(f"   ⚠️ Mã {ticker} không có câu văn nào đạt yêu cầu từ khóa tài chính.")
            return True

        # 3. Đẩy file thành phẩm (Đã lọc sạch rác) ngược lên phân khu news_content của MinIO
        try:
            json_bytes = json.dumps(enriched_articles, ensure_ascii=False, indent=4).encode('utf-8')
            minio_client.put_object(
                bucket_name=BUCKET_RAW,
                object_name=object_output,
                data=io.BytesIO(json_bytes),
                length=len(json_bytes),
                content_type="application/json"
            )
            logger.info(f"💾 [MinIO] Đã lưu {len(enriched_articles)} bài tinh khiết cho **{ticker}** (Bỏ {skipped_count} bài rác)!")
            return True
        except Exception as e:
            logger.error(f"❌ Không thể đẩy file thành phẩm của {ticker} lên MinIO: {e}")
            return False

def main():
    logger.info("🔥 KHỞI ĐỘNG HỆ THỐNG TRÍCH XUẤT NỘI DUNG THEO TỪ KHÓA TRÊN SERVER 🔥")
    
    # Tự động kết nối qua vnstock để lấy danh sách mã chuẩn trực tiếp
    try:
        from vnstock import listing_companies
        df = listing_companies()
        raw_tickers = df['ticker'].tolist()
    except Exception as e:
        logger.error(f"🛑 Không lấy được danh sách mã qua vnstock. Hệ thống dừng: {e}")
        return

    # Lọc bỏ mã lỗi, chỉ giữ lại mã doanh nghiệp thật (3 ký tự chữ)
    clean_tickers = [
        str(t).upper().strip() for t in raw_tickers 
        if len(str(t).strip()) == 3 and str(t).strip().isalpha()
    ]

    crawler = CafeFContentKeywordCrawler()
    checkpoint = crawler.load_checkpoint()
    completed_tickers = checkpoint["completed_tickers"]

    # Loại bỏ những mã đã chạy xong trong quá khứ để chạy cuốn chiếu
    tickers_to_run = [t for t in clean_tickers if t not in completed_tickers]
    total_jobs = len(tickers_to_run)

    if total_jobs == 0:
        logger.info("🎉 Tất cả các mã đã được trích xuất nội dung từ khóa đầy đủ!")
        return

    for idx, ticker in enumerate(tickers_to_run, start=1):
        logger.info(f"\n💼 [{idx}/{total_jobs}] Đang xử lý mã: {ticker}")
        
        success = crawler.process_ticker(ticker)
        
        if success:
            completed_tickers.append(ticker)
            crawler.save_checkpoint(completed_tickers)
        
        # Nghỉ ngơi 1.5 giây giải nhiệt trước khi sang mã tiếp theo
        time.sleep(1.5)

if __name__ == "__main__":
    main()