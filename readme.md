# Finance Chatbot — Trợ lý cổ phiếu Việt Nam qua Telegram

Bot Telegram giúp nhà đầu tư — **đặc biệt là người mới** — có cái nhìn tổng quan về cổ phiếu HOSE / HNX / UPCOM và thị trường: xu hướng, rủi ro quy ra tiền, tin tức đã xác minh, **dự báo xác suất 1 phiên / 1 tuần / 1 tháng**, và **cảnh báo gần thời gian thực**.

> ⚠️ **Tuyên bố miễn trừ:** Bot cung cấp **thông tin thống kê để tham khảo**, không phải khuyến nghị mua/bán hay tư vấn đầu tư. Mọi dự báo đều kèm độ chính xác thực tế đã đo được để người dùng tự đánh giá.

---

## Tính năng (mục tiêu)

| Lệnh | Mô tả | Mốc |
|---|---|---|
| `/start`, `/help` | Giới thiệu, hướng dẫn cho người mới | M1 |
| `/gia FPT` | Giá (trong phiên khi có), biểu đồ nến | M1 → M3 |
| `/tin FPT` | Tin mới nhất kèm nhãn độ tin cậy (✅ chính thức / 🟢 có tài liệu / ⚪ chưa xác minh) và link PDF gốc | M1 |
| `/bctc FPT` | Doanh thu, lợi nhuận 4 quý gần nhất, bảng cân đối, ROE, P/E, P/B… kèm cách hiểu từng chỉ số | M1 |
| `/kythuat FPT` | Xu hướng theo MA20/50/200, RSI, MACD, Bollinger, mức dao động quy ra tiền — diễn giải bằng lời | M1 |
| `/giaithich P/E` | Giải thích 57 thuật ngữ (gõ không dấu được); nút 📖 dưới `/bctc`, `/kythuat` | M1 |
| **`/tongquan FPT`** | **Lệnh chủ lực:** xu hướng, thị trường, dự báo, định giá, tin, rủi ro quy ra tiền, “Người mới nên biết” | M2 → M4 |
| `/thitruong` | Trạng thái thị trường, độ rộng, ngành mạnh/yếu, khối ngoại | M2 |
| `/kiemtra FPT` | Kiểm tra rủi ro: thanh khoản, cảnh báo, biến động, sự kiện sắp tới | M2 |
| `/danhmuc` | Nhập danh mục → rủi ro tập trung, mức lỗ có thể xảy ra | M2 |
| `/theodoi FPT` | Cảnh báo tin chính thức mới, biến động giá, khối lượng bất thường | M3 |
| `/xephang [ngành]` | Top mã theo điểm tổng hợp (khung 1 tháng) | M4 |
| `/dubao FPT` | Dự báo 3 khung thời gian (`/ngaymai`: chỉ khung 1 phiên) | M4 |
| `/hieuqua` | Độ chính xác thực tế của bot — công khai, kể cả khi xấu | M4 |
| `/tacdong FPT` | Tác động của tin gần đây lên giá (sau khi trừ thị trường) | M4 |
| `/tuongtu FPT` | Mã có “DNA” tương tự | sau M4 |
| Hỏi tự do | Trả lời bằng LLM, chỉ dựa trên dữ liệu trong hệ thống, kèm nguồn | sau M4 |

Các khung dự báo **chỉ hiển thị khi model qua cổng đánh giá** ([ARCHITECTURE.md §9.1](ARCHITECTURE.md)); nếu chưa, bot trả lời “không có tín hiệu rõ”. Người dùng công khai thấy giá **trễ 15 phút** ([§10.3](ARCHITECTURE.md)).

---

## Công nghệ

- **Python 3.13**
- **Telegram:** `python-telegram-bot` (v22, async)
- **Dữ liệu:** API công khai của Vietcap gọi trực tiếp bằng `httpx` (không dùng `vnstock` — đã bị PyPI cách ly), API tin tức SSI, công bố thông tin HOSE/HNX/UBCKNN; giai đoạn sau: API dữ liệu chính thức của công ty chứng khoán (SSI FastConnect / DNSE)
- **Lưu trữ gọn, không cần server:** file Parquet trong `data/` (đọc bằng pandas / DuckDB) · SQLite `data/app.db` (người dùng, theo dõi, cảnh báo, nến 1 phút) · bộ nhớ tiến trình (giá trong phiên). MinIO chỉ là tuỳ chọn để sao lưu
- **Một tiến trình** asyncio chạy bot + lịch cuối ngày + thu thập trong phiên; việc nặng chạy trong tiến trình con
- **Chi phí: 0 đồng** khi chạy trên máy cá nhân. Phần tuỳ chọn trả phí: VPS chạy 24/7, LLM cho hỏi đáp tự do ([ARCHITECTURE.md §12](ARCHITECTURE.md))
- **Đọc PDF tin tức:** pdfplumber + Tesseract OCR tiếng Việt (pdf2image)
- **ML:** pandas, scikit-learn, LightGBM, Optuna, SHAP
- **Lập lịch:** APScheduler
- **Kiểm thử:** pytest

---

## Cấu trúc thư mục

```
finance_chatbot/
├── app/             # Điểm khởi động duy nhất: bot + jobs + realtime
├── core/            # Cấu hình, lưu trữ (Parquet local/MinIO), SQLite, quy ước đường dẫn, lịch giao dịch
├── pipelines/       # Thu thập & làm sạch dữ liệu cuối ngày: giá, chỉ số, tin + PDF, BCTC
├── realtime/        # Thu thập trong phiên: giá, tin, nến 1 phút, cảnh báo
├── features/        # Chỉ báo kỹ thuật, cơ bản, yếu tố, rủi ro, thị trường
├── ml/              # Nghiên cứu yếu tố, dự báo đa khung, xếp hạng, event study, đánh giá
├── bot/             # Telegram bot: handlers, services, định dạng, gửi cảnh báo
├── jobs/            # Lịch chạy cuối ngày
├── notebooks/       # Notebook nghiên cứu (không import từ code chính)
├── reports/         # Báo cáo nghiên cứu & đánh giá model
├── sources/         # Client gọi API bên ngoài (Vietcap...)
├── scripts/         # Script chạy một lần
├── tests/
├── data/            # Dữ liệu Parquet + app.db — KHÔNG commit
├── legacy/          # Code cũ — KHÔNG import
├── .env.example
├── requirements.txt
├── readme.md
├── ARCHITECTURE.md  # Thiết kế chi tiết — đọc trước khi code
└── PROJECT_PLAN.md  # Kế hoạch theo giai đoạn, tiêu chí hoàn thành
```

- Thiết kế, dữ liệu, thuật toán, pháp lý: [ARCHITECTURE.md](ARCHITECTURE.md)
- Kế hoạch, đầu việc, tiêu chí hoàn thành: [PROJECT_PLAN.md](PROJECT_PLAN.md)

---

## Cài đặt

```bash
# 1. Tạo môi trường ảo
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # Linux/macOS

# 2. Cài thư viện
pip install -r requirements.txt

# 3. Cài phần mềm cho OCR (ngoài pip)
#    - Tesseract OCR + gói tiếng Việt "vie": https://github.com/UB-Mannheim/tesseract/wiki (Windows)
#    - Poppler (cho pdf2image): https://github.com/oschwartz10612/poppler-windows/releases
#    Linux: sudo apt install tesseract-ocr tesseract-ocr-vie poppler-utils

# 4. Tạo file cấu hình
copy .env.example .env          # Windows  (Linux/macOS: cp .env.example .env)
# rồi điền giá trị thật vào .env
```

Không cần Docker hay cài cơ sở dữ liệu: thư mục `data/` và file SQLite `data/app.db` được tạo tự động (kèm bảng) ở lần chạy đầu.

### Biến môi trường (`.env`)

| Biến | Ví dụ | Ý nghĩa |
|---|---|---|
| `ENVIRONMENT` | `development` | `development` / `production` |
| `TELEGRAM_BOT_TOKEN` | `123456:ABC...` | Token từ [@BotFather](https://t.me/BotFather) |
| `TELEGRAM_ADMIN_IDS` | `11111111,22222222` | User ID được dùng lệnh quản trị, nhận báo lỗi |
| `DATA_DIR` | `data` | Thư mục chứa Parquet và `app.db` |
| `STORAGE_BACKEND` | `local` | `local` (mặc định) / `minio` |
| `MINIO_ENDPOINT` | `s3.example.com` | (Tuỳ chọn) host MinIO, **không** kèm `http(s)://`. Dùng để sao lưu hoặc đọc dữ liệu cũ |
| `MINIO_SECURE` | `True` | `True` nếu MinIO chạy HTTPS |
| `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` | | Thông tin đăng nhập MinIO |
| `MINIO_BUCKET` | | Bucket của dự án |
| `PRICE_SOURCE` | `vci_poll` | `vci_poll` / `ssi_fc` / `dnse` |
| `SSI_FC_CONSUMER_ID` / `SSI_FC_CONSUMER_SECRET` | | (Giai đoạn 10) API dữ liệu SSI FastConnect |
| `PRICE_DELAY_MINUTES` | `15` | Độ trễ giá hiển thị cho người dùng công khai |
| `TESSERACT_CMD` | `C:\Program Files\Tesseract-OCR\tesseract.exe` | (Windows) đường dẫn Tesseract |
| `POPPLER_PATH` | `C:\poppler\Library\bin` | (Windows) thư mục bin của Poppler |

> 🔒 **Không bao giờ** ghi giá trị thật của key/mật khẩu vào code, `docker-compose.yml` hay commit. Chỉ đặt trong `.env` (đã nằm trong `.gitignore`). Bot dùng long polling nên không cần mở cổng nào ra internet.

---

## Chạy dự án

Một tiến trình duy nhất:

```bash
python -m app.main                  # bot + lịch cuối ngày + thu thập trong phiên
python -m app.main --only bot       # khi phát triển: chỉ chạy một phần (bot | jobs | realtime)
python -m jobs.run update_prices    # chạy tay một task cuối ngày
```

Chạy thủ công từng pipeline:

```bash
python -m pipelines.indices --holidays            # VNINDEX, VN30, HNXIndex + sinh ngày nghỉ
python -m pipelines.prices --group VN30           # cập nhật VN30 (45 ngày gần nhất)
python -m pipelines.prices --ticker FPT VCB       # vài mã
python -m pipelines.prices --group HOSE --full    # tải lại toàn bộ lịch sử từ 2010
python -m pipelines.symbols                        # danh mục cổ phiếu, kể cả đã huỷ niêm yết
python -m pipelines.prices --group DELISTED --full # giá mã đã huỷ niêm yết (Vietcap: chỉ từ 2022)
python -m pipelines.news update --group HOSE HNX UPCOM   # tải tin mới từ SSI, phân loại theo tiêu đề
python -m pipelines.news classify                 # phân loại lại mọi tin sau khi sửa config/news_types.yaml
python -m pipelines.news_pdf --all               # tải & đọc PDF, chấm độ tin cậy
python -m pipelines.financials --group VN30       # BCTC năm + quý + chỉ số (từ 2018); bỏ qua mã không đổi
python -m pipelines.corporate_actions --group VN30          # sự kiện quyền + dựng lại giá gốc, cờ trần/sàn
python -m pipelines.corporate_actions --group VN30 --rebuild-only  # chỉ dựng lại giá gốc (sau khi cập nhật giá)
python -m pipelines.corporate_actions --group HOSE HNX UPCOM --resume  # chạy tiếp lượt bị dừng (Ctrl+C, tắt máy)
python -m scripts.data_quality_report --show 30   # báo cáo chất lượng giá → reports/data_quality/

pytest                                           # kiểm thử
```

> Luôn chạy bằng `python -m ...` từ thư mục gốc — **không** chỉnh `sys.path` trong code.

---

## Lộ trình

Chi tiết từng giai đoạn, tiêu chí hoàn thành và ước lượng: [PROJECT_PLAN.md](PROJECT_PLAN.md).

- [ ] **0 — Dọn nền:** khoá tài khoản MinIO cũ, dựng `core/`, chuyển code cũ vào `legacy/`
- [ ] **1 — Dữ liệu chuẩn:** VN30 trước rồi mở rộng; giá điều chỉnh, chỉ số, tin, BCTC, khối ngoại + báo cáo chất lượng
- [ ] **2 — Bot tra cứu:** `/gia`, `/tin`, `/bctc`, `/kythuat`, `/giaithich` → **M1**
- [ ] **3 — PDF & độ tin cậy:** đọc PDF (text + OCR), nhãn ✅🟢⚪
- [ ] **4 — Tự động hoá cuối ngày**
- [ ] **5 — Tổng quan & rủi ro:** `/tongquan`, `/kiemtra`, `/danhmuc`, `/thitruong` → **M2**
- [ ] **6 — Thời gian thực A:** polling giá & tin, cảnh báo tin ✅, `/theodoi` → **M3**
- [ ] **7 — Đánh giá & nghiên cứu yếu tố:** hạ tầng chống rò rỉ, `/xephang` bản thử nghiệm
- [ ] **8 — Tác động tin tức:** event study, `/tacdong`
- [ ] **9 — Dự báo đa khung:** 1 tháng → 1 tuần → 1 phiên, `/dubao`, `/hieuqua` → **M4**
- [ ] **10 — Thời gian thực B:** streaming chính thức, nến 1 phút, cảnh báo khối lượng
- [ ] **11 — Vận hành & nâng cao:** deploy, pháp lý, hỏi đáp LLM, `/tuongtu`

---

## Quy ước làm việc

- Mọi cấu hình đọc qua `core.config.settings` — không gọi `os.getenv` rải rác.
- Mọi đường dẫn dữ liệu tạo qua `core.paths`; đọc/ghi qua `core.storage` và `core.db` — không viết chuỗi cứng.
- Dùng `logging`, không dùng `print`.
- Mọi tin nhắn bot có dự báo đi qua `bot/wording.py` (miễn trừ, không từ “nên mua/bán”).
- Model chỉ hiển thị khi qua cổng đánh giá; mọi dự báo được ghi lại để đo hiệu quả thực tế.
- Mỗi module mới có ít nhất một test trong `tests/`.
- Commit nhỏ, mô tả rõ; không commit dữ liệu, log, `.env`.
