# Kế hoạch dự án — Finance Chatbot

Tài liệu này chia dự án thành các giai đoạn. Mỗi giai đoạn gồm: đầu việc, sản phẩm bàn giao, **tiêu chí hoàn thành** (đo được), ước lượng thời gian và rủi ro.
Thiết kế kỹ thuật nằm trong [ARCHITECTURE.md](ARCHITECTURE.md) (viết tắt **AR §x** = mục x). File này trả lời câu hỏi *làm gì, theo thứ tự nào, khi nào thì coi là xong*.

> Ước lượng tính cho **1 người làm bán thời gian (~15 giờ/tuần)**. Nếu làm toàn thời gian thì chia khoảng 2,5.

---

## Định hướng sản phẩm

Bot giúp nhà đầu tư — đặc biệt là **người mới** — có **cái nhìn tổng quan** về mã và thị trường, kèm **dự báo xác suất** nhiều khung thời gian và **cảnh báo gần thời gian thực**.

Nguyên tắc sắp xếp thứ tự:
1. **Giá trị sớm cho người dùng:** thẻ tổng quan và kiểm tra rủi ro (không cần ML) ra trước — đã hữu ích cho người mới.
2. **Đo trước, dự báo sau:** hạ tầng đánh giá chống rò rỉ xây xong **trước** model đầu tiên.
3. **Khung dài trước, khung ngắn sau:** 1 tháng → 1 tuần → 1 phiên. Khung càng ngắn càng khó và càng dễ tự lừa mình.
4. **Thời gian thực làm 2 bước:** polling đơn giản trước, streaming chính thức sau.
5. **Gọn & 0 đồng:** một máy, một tiến trình, SQLite + Parquet; không Docker, Redis hay PostgreSQL cho tới khi có số đo cho thấy cần (AR §2.4).
6. **Dữ liệu có chọn lọc:** VN30 trước, rồi mở rộng; lấy lịch sử theo bảng AR §4.4, không “lấy hết mọi thứ”.

---

## Tổng quan

| GĐ | Tên | Kết quả chính | Ước lượng | Phụ thuộc |
|---|---|---|---|---|
| 0 | Dọn nền | Repo sạch, `core/` chạy được, bí mật an toàn | 1 tuần | — |
| 1 | Dữ liệu chuẩn | Giá điều chỉnh, chỉ số, tin, BCTC, khối ngoại + kiểm tra chất lượng | 2–3 tuần | 0 |
| 2 | Bot tra cứu | `/gia`, `/tin`, `/bctc`, `/kythuat`, `/giaithich` | 2 tuần | 1 |
| 3 | PDF & độ tin cậy | Đọc PDF (text + OCR), nhãn ✅🟢⚪ | 2–3 tuần | 1 |
| 4 | Tự động hoá cuối ngày | Scheduler hằng ngày, báo lỗi admin | 1 tuần | 1, 3 |
| 5 | **Tổng quan & rủi ro** | `/tongquan` (chưa dự báo), `/kiemtra`, `/danhmuc`, `/thitruong` | 2–3 tuần | 2, 4 |
| 6 | Thời gian thực A | Polling giá & tin, hàng đợi trong bộ nhớ, cảnh báo tin ✅, `/theodoi` | 2–3 tuần | 3, 5 |
| 7 | Đánh giá & nghiên cứu yếu tố | Hạ tầng chống rò rỉ, báo cáo yếu tố, `/xephang` bản 0 | 3–4 tuần | 4 |
| 8 | Tác động tin tức | Event study, phân loại sự kiện, `/tacdong` | 3–4 tuần | 3, 7 |
| 9 | **Dự báo đa khung** | 1 tháng → 1 tuần → 1 phiên, `/dubao`, `/hieuqua` công khai | 5–7 tuần | 7 (8 cho feature tin) |
| 10 | Thời gian thực B | Streaming chính thức, nến 1 phút, cảnh báo giá/khối lượng | 2–3 tuần | 6 |
| 11 | Vận hành & nâng cao | Deploy, pháp lý, hỏi đáp LLM, `/tuongtu`, nâng cấp thuật toán | liên tục | 9 |

```
0 ─► 1 ─┬─► 2 ──────────┐
        ├─► 3 ─► 4 ─────┴─► 5 ─► 6 ─────────────► 10
        │        │
        │        └─► 7 ─┬─► 8 ─┐
        │               └──────┴─► 9 ─► 11
```

**Các mốc phát hành:**

| Mốc | Sau GĐ | Người dùng có gì | Tổng thời gian (ước lượng) |
|---|---|---|---|
| **M1 — Tra cứu** | 2 | Giá, tin, BCTC, kỹ thuật cuối ngày | ~6 tuần |
| **M2 — Tổng quan cho người mới** | 5 | Thẻ tổng quan, kiểm tra rủi ro, danh mục, thị trường | ~14 tuần |
| **M3 — Theo dõi** | 6 | Cảnh báo tin chính thức gần thời gian thực | ~17 tuần |
| **M4 — Dự báo** | 9 | Dự báo 3 khung trong `/tongquan`, xếp hạng, độ chính xác công khai | ~30 tuần |

GĐ 2 và 3 làm song song được; GĐ 7 bắt đầu được ngay sau GĐ 4, song song với 5–6.

---

## Giai đoạn 0 — Dọn nền (1 tuần)

**Đầu việc**
- [x] MinIO (của anh mentor, đã đồng ý cho dùng): bot chỉ dùng thư mục con `MINIO_PREFIX` trong bucket chung; mật khẩu cũ đã gỡ khỏi lịch sử git trước khi push. Tạo bot qua @BotFather, lấy user ID admin.
- [x] Commit chốt trạng thái hiện tại (sau khi quét bí mật).
- [x] Gỡ mọi giá trị bí mật khỏi `docker-compose.yml` và `config/settings.py`; dùng `.env` + `.env.example`. `.gitignore` thêm `data/`, `logs/`, `.env`.
- [x] Chuyển `ingestion/`, `processing/`, `utils/`, `features/` cũ, `main.py`, `generate_tickers.py` vào `legacy/`.
- [x] Dựng `core/`: `config.py`, `storage.py` (backend `local` + `minio`), `db.py` (SQLite + migrations), `paths.py`, `tickers.py`, `calendar.py` (ngày giao dịch, ngày lễ, giờ phiên), `log.py`.
- [x] Bỏ vnstock (bị PyPI cách ly 09/2026) → `sources/vci.py` gọi thẳng API Vietcap; tách `requirements.txt` / `requirements-dev.txt`.
- [x] `pytest`, `ruff`, pre-commit hook chặn commit `.env`.

**Tiêu chí hoàn thành**
- `core.storage` đọc/ghi được Parquet ở `data/`.
- `core.db` tạo được `data/app.db` với các bảng ở AR §4.3.
- `git grep` không tìm thấy key/mật khẩu nào.
- `pytest` xanh (test `paths`, `config`, `calendar`, `storage`, `db`).

**Rủi ro:** lịch sử git vẫn chứa bí mật cũ. Đổi mật khẩu là đủ; chỉ viết lại lịch sử nếu repo sẽ công khai.

---

## Giai đoạn 1 — Dữ liệu chuẩn (2–3 tuần)

**Đầu việc**
- [ ] Tải lại từ nguồn công khai theo bảng phạm vi dữ liệu (AR §4.4). Dữ liệu MinIO cũ: chỉ **tin SSI** đáng dùng lại (516k tin 2019–05/2026, cần khử trùng và tải bù 12/2020–11/2021); giá và BCTC cũ không dùng (kiểm kê 07/12/2026).
- [x] `sources/vci.py`, `pipelines/prices.py`, `pipelines/indices.py` (VNINDEX, VN30, HNXIndex) + sinh ngày nghỉ từ VN-Index — ✅ toàn thị trường: 1.516 cổ phiếu HOSE/HNX/UPCOM, ~4 triệu phiên, lưu trên MinIO.
- [ ] Làm trọn vẹn cho **VN30** trước (giá, tin, BCTC), sau đó mới mở rộng ra universe thanh khoản.
- [ ] `pipelines/prices.py`: OHLCV, dedup, **giá điều chỉnh** (`adj_close`), cờ trần/sàn. — ✅ 07/12/2026: nguồn trả sẵn giá điều chỉnh; giá gốc + cờ trần/sàn dựng lại trong `pipelines/unadjusted.py`, kiểm chứng bằng bước giá (VN30: 98,9% phiên, 0 phiên vượt biên độ). 08/12/2026: đã chạy toàn thị trường (1.516 mã, kiểm chứng trung bình 93,8% phiên, 1.230 mã ≥ 99%). Phiên vượt biên độ 1.686 → 433 sau khi sửa: trần/sàn cách tham chiếu ít nhất 1 bước giá (cổ phiếu giá thấp), bước giá HOSE cũ trước 12/09/2016, sàn trước một lần huỷ niêm yết không kèm chuyển sàn (NHH). DCS 185 phiên (nguồn ghi HOSE nhưng giá theo biên độ HNX) → sửa tay trong `config/exchange_overrides.yaml`. Còn lại 248 phiên ở 137 mã, 160 phiên có sự kiện quyền trong ±5 ngày (68 mã thiếu giá quyền mua, sự kiện không kiểm chứng được). Còn: xem tay nhóm này, cờ trần/sàn cho UPCOM.
- [ ] `pipelines/corporate_actions.py`, `pipelines/indices.py` (VN-Index, VN30, chỉ số ngành). — ✅ sự kiện quyền + chuyển sàn + huỷ niêm yết (Vietcap IQ, từ ~2007), đã chạy VN30, 08/12/2026 chạy toàn thị trường; có `--resume` để chạy tiếp lượt bị dừng. Còn: chỉ số ngành.
- [ ] `pipelines/foreign_flow.py` — nếu nguồn có dữ liệu khối ngoại.
- [ ] `pipelines/news.py`: SSI + công bố thông tin, dedup, giờ công bố chuẩn múi giờ; phân loại sơ bộ theo từ khoá tiêu đề (`config/news_types.yaml`) để quyết định có tải PDF hay không. — ✅ phần SSI (nhập tin cũ, tải tin mới), phân loại từ khoá; còn: công bố thông tin của sở.
  - ✅ 07/12/2026: SSI xong — 540.661 tin, 1.664 mã, 02/2019 → nay (500k nhập từ dữ liệu cũ + 40k tải mới), 58% có link PDF. **Lỗ hổng 2021 nằm ở chính SSI** (~5–25 tin/mã/nửa năm) → cần nguồn công bố thông tin HOSE/HNX (GĐ 3).
  - ✅ 08/12/2026: phân loại theo tiêu đề (`pipelines/news_types.py`, `config/news_types.yaml`): 20 loại, 4 nhóm (quan trọng → tải PDF, trung bình → giữ link, hành chính/tự sinh → không tải); tiêu đề không khớp thì theo mã danh mục SSI. Chấm tay 2 mẫu ngẫu nhiên × 200 tin: 94,5% và 93% đúng loại (trước khi sửa lỗi từ mỗi mẫu). Toàn bộ 540.661 tin: 32% tín hiệu SSI tự sinh (không tiêu đề), 27% quan trọng, 25% trung bình, 15% hành chính, 2% chưa rõ loại. Tin quan trọng có PDF: 107k (52k trong 3 năm gần nhất) — quy mô tải PDF cho GĐ 3.
- [x] `pipelines/financials.py`: BCTC năm + quý, **kèm ngày công bố** — ✅ toàn thị trường (1.512/1.516 mã có giá; BMK, HAV, PLO, SD8 nguồn không có): 4 báo cáo + chỉ số tài chính, nguồn Vietcap IQ, lưu trên MinIO. ~280 mã UPCOM chỉ có BCTC năm. Nguồn **chỉ có từ 2018** (không đạt mốc ~2015; cần nguồn khác nếu muốn xa hơn).
- [x] Danh sách mã gồm cả **mã đã huỷ niêm yết**. — ✅ 08/12/2026: `pipelines/symbols.py` → `processed/reference/symbols.parquet` (1.758 cổ phiếu: 1.516 đang niêm yết + 242 đã huỷ, kèm phiên đầu/cuối để dựng danh sách mã tại từng ngày); `--group DELISTED` cho mọi pipeline. Giá: 207/242 mã (408k phiên). **Giới hạn:** Vietcap chỉ giữ mã huỷ **từ 2022** — dò cả 17.576 mã 3 chữ cái qua API giá, không mã nào ngoài danh sách có dữ liệu → mã rời sàn 2010–2021 thiếu, kiểm tra mô hình trước 2022 vẫn lệch theo mã sống sót; cần nguồn khác (danh sách huỷ niêm yết HOSE/HNX + giá từ nguồn khác).
- [x] `scripts/data_quality_report.py`: ngày thiếu, giá âm/0, nhảy giá > biên độ, trùng lặp. — ✅ 07/12/2026 đã viết: phiên thiếu chia theo nguyên nhân (mã ít thanh khoản không có giao dịch, chuyển sàn, diện hạn chế chỉ giao dịch thứ Sáu, còn lại là đáng ngờ). Lần chạy đầu: 1.516 mã, 76% không có vấn đề, 484 phiên thiếu đáng ngờ ở 45 mã, 0 phiên trùng / vào ngày nghỉ / giá lỗi, 274 mã ngừng cập nhật > 10 phiên. 08/12/2026 chạy lại với giá gốc toàn thị trường: 878 mã (58%) không có vấn đề, 365 phiên thiếu đáng ngờ ở 30 mã, 433 phiên vượt biên độ ở 138 mã (báo cáo `reports/data_quality/2026-12-08.md`). Chạy lại 08/12/2026 sau khi thêm mã đã huỷ niêm yết + sửa sàn DCS: 1.723 mã, 1.024 (59%) không có vấn đề, 455 phiên thiếu đáng ngờ ở 39 mã, 279 phiên vượt biên độ ở 153 mã; mã đã huỷ không bị tính là ngừng cập nhật. Còn: xem tay các mã đáng ngờ.

**Tiêu chí hoàn thành**
*Viết lại 08/12/2026 theo giới hạn đã biết của nguồn công khai — mục tiêu cũ ghi trong ngoặc.*
- Giá: toàn thị trường từ 2010 (hoặc từ ngày niêm yết). — ✅
- BCTC: từ **2018** (cũ: ~2015) — Vietcap IQ không có trước 2018. — ✅ trong giới hạn nguồn
- Tin (tiêu đề): từ **2019** (cũ: ~2018) — SSI không có trước 2019; 2021 thưa ngay tại nguồn. — ✅ trong giới hạn nguồn
- Mã đã huỷ niêm yết: có trong danh mục và có giá — **chỉ mã huỷ từ 2022** (Vietcap không giữ mã cũ hơn). — ✅ trong giới hạn nguồn
- 0 bản ghi trùng, 0 phiên vào ngày nghỉ, 0 giá lỗi. — ✅ (báo cáo chất lượng 08/12/2026)
- Phiên vượt biên độ trần/sàn (HOSE/HNX, từ 2014): còn lại đều đã liệt kê trong báo cáo chất lượng, nguyên nhân đã biết hoặc đang xem tay (cũ: mọi cú nhảy đều giải thích được). — ⏳ còn 275 phiên ở 149 mã (gồm cả mã đã huỷ niêm yết), phần lớn quanh sự kiện quyền thiếu giá quyền mua
- Chạy lại pipeline 2 lần cho cùng kết quả. — ✅ 08/12/2026 trên VN30: sự kiện quyền tải lại giống hệt; giá chỉ khác ở phiên mới và BID (Vietcap vừa điều chỉnh); giá gốc dựng lại 2 lần giống hệt 90/90 bảng. Kiểm tra này lộ 2 lỗi, đã sửa: (1) Vietcap điều chỉnh lịch sử ngay từ sáng ngày GDKHQ (BID 08/12/2026) → giá gốc cả mã bị xoá; (2) làm tròn giá tham chiếu theo sai số dấu phẩy động và nửa-về-chẵn thay vì nửa-lên như sở (MWG 16/06/2022)

**Giới hạn đã biết** (ghi vào mọi kết quả kiểm tra mô hình): trước 2022 danh sách mã vẫn lệch theo mã sống sót; BCTC chỉ từ 2018 nên đặc trưng tăng trưởng nhiều năm chỉ tính được từ ~2020. Cần nguồn khác (HOSE/HNX, công ty chứng khoán) nếu muốn vượt các mốc này.

**Rủi ro:** Vietcap đổi API hoặc giới hạn request → bọc trong adapter, retry + checkpoint.

---

## Giai đoạn 2 — Bot tra cứu (2 tuần)

**Đầu việc**
- [x] `bot/main.py` (long polling), `/start`, `/help` viết cho người mới.
- [x] `/gia` (giá cuối ngày + biểu đồ nến, toàn thị trường), `/tin`, `/bctc` (toàn thị trường, tự chuyển sang BCTC năm khi mã không có BCTC quý), `/kythuat` (MA20/50/200, RSI, MACD, Bollinger, ATR quy ra tiền, thanh khoản — diễn giải bằng luật cố định; `features/technical.py` khớp pandas-ta).
- [x] `bot/glossary.py` + `/giaithich` + nút “Giải thích thuật ngữ” — 57 thuật ngữ, tra không dấu, gợi ý khi gõ sai; nút dưới `/bctc`, `/kythuat`.
- [x] `bot/wording.py`: dòng miễn trừ chuẩn, danh sách từ cấm (AR §10.1) + test.
- [x] Gợi ý mã khi gõ sai; cache 10 phút; giới hạn tần suất.

**Tiêu chí hoàn thành**
- Mọi lệnh trả lời < 3 giây (có cache < 1 giây). — ✅ < 3 giây trên MinIO (`/bctc` ~1,2 s); có cache trong RAM (`CachedStorage`, TTL 10 phút, giới hạn 256 MB): đọc lại ~0,03 s.
- ≥ 40 thuật ngữ trong glossary.
- Bot không gọi API bên ngoài; có test định dạng tin nhắn và test từ cấm.

---

## Giai đoạn 3 — PDF & độ tin cậy (2–3 tuần)

**Đầu việc**
- [x] Lấy mẫu ~200 tin có PDF: tỉ lệ PDF có lớp chữ / scan / lỗi tải. — ✅ 08/12/2026: 200 tin nhóm quan trọng (150 trong 3 năm gần, 50 cũ hơn), HOSE + HNX, PDF đều trên máy chủ FiinGroup/StoxPlus:
  - **83,5% bản scan** (không có lớp chữ), ~11% có lớp chữ OCR kém của máy scan (mất dấu: "BAo cAo vt NGiy") → cũng phải OCR lại, **chỉ ~5% có lớp chữ tiếng Việt dùng được**, 0,5% không đọc được, **0% link chết**. Tỉ lệ gần như không đổi theo thời gian và theo sàn.
  - Số trang: trung vị 3, p90 38, tối đa 303; BCTC trung vị 18 trang. Dung lượng trung vị 1,2 MB.
  - Khối lượng (3 năm gần: 52.310 tin quan trọng có PDF), OCR 3 trang đầu, ~3 s/trang: mọi loại ~140k trang ≈ 29 giờ (4 luồng); **bỏ KQKD + cổ tức** (số liệu đã có từ BCTC Vietcap IQ và sự kiện quyền) ~62k trang ≈ 13 giờ. Tin mới ~49 PDF quan trọng/ngày → vài phút.
- [x] Đo OCR trên chính 200 file mẫu: tốc độ thật, lỗi dấu tiếng Việt (Tesseract `vie`; nếu kém → VietOCR/PaddleOCR). — ✅ 08/12/2026, Tesseract 5.4.0 + `vie` (tessdata_best), 300 DPI, 3 trang đầu (481 trang), 0 file lỗi. **Tesseract `vie` đạt, chưa cần VietOCR/PaddleOCR**:
  - **CER 3,73%** (trung vị 2,75%; 14/20 file ≤ 5%) trên 20 file scan ngẫu nhiên, 9.480 ký tự chuẩn chép tay theo ảnh; bỏ chữ viết tay (số công văn, ngày ký: OCR đọc sai gần hết → không tin các trường này từ OCR). ~28% lỗi là sai dấu, chủ yếu chữ in hoa đậm ("CỔ PHẦN" → "CÓ PHÀN"). Kém nhất: trang mục lục bỏ sót cột số trang (17%), bản scan mờ (~7%).
  - `vie+eng` **kém hơn** (CER 6,11%), kể cả trên văn bản tiếng Anh chỉ ngang `vie` → dùng `vie`.
  - Tỉ lệ âm tiết OCR có trong từ điển tiếng Việt: trung vị 96% (bản scan); bản cũ/mới như nhau; giao dịch nội bộ thấp nhất (89%, biểu mẫu bảng). File tiếng Anh bị chấm thấp nhưng OCR đúng.
  - **Trang scan lộn ngược**: OSD báo xoay 180° nhưng tin cậy thấp → cách dùng: OCR bình thường, chỉ khi độ tin cậy trung bình < 60 mới thử xoay (góc OSD, mặc định 180°) và giữ bản tốt hơn. File GER: 30% → 97,5% âm tiết hợp lệ; không trang nào bị xoay nhầm.
  - Tốc độ: 3,2 s/trang/luồng (render 0,16 s), 4 tiến trình × 1 luồng (`OMP_THREAD_LIMIT=1`) → **0,85 s/trang**: ~62k trang (bỏ KQKD + cổ tức) ≈ **15 giờ**, ~140k trang ≈ 33 giờ.
- [x] `pipelines/cleaning/pdf_extractor.py`: **OCR là đường chính** (lớp chữ chỉ dùng khi đạt kiểm tra dấu tiếng Việt), OCR vài trang đầu. Tesseract `vie` 300 DPI, thử xoay khi độ tin cậy < 60, lưu độ tin cậy trung bình làm `extract_quality`. — ✅ 08/12/2026: `extract()` 3 trang đầu, chọn lớp chữ/OCR theo từng trang, interface `OcrEngine`; dùng `pypdfium2` (không cần Poppler); giới hạn 50 MB (3% PDF mẫu > 20 MB). Văn bản chuẩn 20 dải ảnh ở `tests/fixtures/ocr_gt`, đo lại bằng `python -m scripts.ocr_cer` (3,71%) và `scripts.ocr_benchmark`. Việc bỏ PDF KQKD + cổ tức thuộc `news_pdf.py`.
- [x] `pipelines/news_pdf.py` — ✅ 08/12/2026: tin `important` có PDF, 3 năm gần, **bỏ KQKD + cổ tức**, mới nhất trước; tải 4 luồng (≥ 0,5 s/máy chủ, `sources/pdf.py`), OCR 4 tiến trình; kết quả ở bảng riêng `processed/news_pdf/{MÃ}.parquet` (`news.merge` sẽ xoá cột lạ nếu ghi vào bảng tin); idempotent, lỗi tạm thời thử lại tối đa 3 lần; ghi sau mỗi 100 tin. PDF gốc chỉ lưu khi `--keep-pdf` (~44 GB). Chạy thử 12 tin thật: 12/12 ok. `process_one()` cho GĐ 6.
- [ ] Chạy `python -m pipelines.news_pdf run` toàn bộ (~23k PDF, ~15 giờ với 4 tiến trình).
- [x] `pipelines/credibility.py`, `config/trusted_sources.yaml`. — ✅ 08/12/2026: luật cố định, mỗi tin kèm câu lý do. Khảo sát 540.661 tin: tin HOSE/HNX luôn có link bài gốc trên hsx.vn / hnx.vn, nhưng PDF là bản sao trên máy chủ FiinGroup/StoxPlus → ✅ xét theo **nguồn + domain link bài gốc** (không theo domain PDF như AR §6.2 cũ) và không cần chờ OCR. 🟢 = nguồn khác có PDF đọc được và nội dung nhắc tới mã CK / tên công ty (`doc_match`, khớp 196/200 PDF đã OCR). Kết quả: ✅ 342.806 (63%), ⚪ 197.855 (171k là tín hiệu SSI tự sinh; bỏ chúng thì ✅ 93%), 🟢 0 — báo chí gần như không kèm PDF (17/26k tin, chưa nằm trong phạm vi `news_pdf`). Tier tính lúc đọc, không lưu bảng. Chưa làm: đối chiếu con số với BCTC (GĐ 8).
- [x] Viết các hàm xử lý tin dạng **xử lý từng tin một** để GĐ 6 dùng lại trong phiên. — ✅ 08/12/2026: `pipelines/news_item.py` — `prepare` (nhanh, không mạng: chuẩn hoá, phân loại, tier tạm; tin ✅ là tier cuối nên cảnh báo được trước khi OCR) → `news_pdf.process_one` (chậm, chạy trong tiến trình con) → `complete` (tier cuối, `doc_match`) → `save` theo lô (idempotent, dùng lại kết quả PDF đã có). `from_ssi` cho tin SSI thô; nguồn sở sau này chỉ cần tạo dòng cùng cột. `news_pdf.wants_pdf` = bản một-tin của `candidates` (test đối chiếu). Thử trên tin thật BID: ✅ ngay, OCR 2 trang 5,2 s, PDF khớp mã.
- [x] `/tin` hiển thị ✅🟢⚪ và link PDF. — ✅ 08/12/2026, kèm chú thích trong `/help`; bỏ tín hiệu tự sinh không tiêu đề khỏi `/tin`.

**Tiêu chí hoàn thành**
- ~~≥ 95% PDF có lớp chữ trích xuất đúng~~ — bỏ 08/12/2026: chỉ ~5% PDF có lớp chữ dùng được (mẫu 200 file).
- Lớp chữ có sẵn chỉ được dùng khi qua kiểm tra dấu tiếng Việt; còn lại OCR.
- OCR: tỉ lệ lỗi ký tự < 5% trên 20 file scan (kiểm tay) — **tiêu chí chính**. ✅ 08/12/2026: 3,73% (Tesseract `vie`, chưa tính chữ viết tay).
- Kiểm tay 100 tin: ≥ 90% gán đúng tier. — ⏳ mẫu đã xuất: `python -m pipelines.credibility sample` → `reports/credibility/sample_2026-12-08.csv` (50 ✅ + 50 ⚪, một nửa có PDF đã đọc), chờ chấm cột `dung_tier`.

**Rủi ro:** OCR sai dấu, sai số trong bảng → thử VietOCR/PaddleOCR; con số quan trọng đối chiếu BCTC.

---

## Giai đoạn 4 — Tự động hoá cuối ngày (1 tuần)

**Đầu việc**
- [x] `jobs/scheduler.py` theo AR §5.2; bỏ qua ngày nghỉ (từ `core/calendar.py`). — ✅ 08/12/2026: vòng lặp tự viết (không APScheduler), **chạy bù lần chạy gần nhất đã lỡ** của mỗi task khi khởi động (máy không bật liên tục), phụ thuộc giữa task, thử lại 3 lần. 10 task: giá, chỉ số, giá gốc, tin, PDF tin 7 ngày (ngày giao dịch); sao lưu (hằng đêm); danh mục mã, BCTC, sự kiện quyền (thứ 7), báo cáo chất lượng (CN). Chạy tay `python -m jobs.run`.
- [x] `app/main.py`: một tiến trình chạy bot + lịch jobs; task nặng chạy trong tiến trình con. — ✅ mọi task là tiến trình con, giới hạn thời gian, dừng cả cây tiến trình khi quá giờ; `--only bot|jobs`.
- [x] Bảng `job_runs`; chạy bù task chưa xong khi khởi động lại; job lỗi → nhắn admin. — ✅ lần chạy bị ngắt (máy tắt giữa chừng) tính là lỗi và chạy lại; lỗi và cảnh báo (dòng WARNING trong log task) đều nhắn admin, đã che bí mật.
- [ ] Tự khởi động lại khi tiến trình chết (Task Scheduler / NSSM) + sao lưu `data/` hằng đêm (AR §11). — ✅ code: `scripts/windows/install_task.ps1` (chạy khi đăng nhập, chết thì chạy lại sau 1 phút), task `backup` (database → `backup/app/`, giữ 14 bản; kéo tin/OCR/danh mục từ MinIO về máy). Còn: cài task trên máy. Database: máy chủ PostgreSQL cũ từ chối kết nối cổng 5432 (08/12/2026) → **tạm dùng SQLite** `data/app.db` (đã thử sao lưu lên `backup/app/`). Sau: Neon free hoặc PostgreSQL trên Oracle VM — nếu Neon thì phải giảm số lần lịch đọc `job_runs` (hiện mỗi phút) để database được ngủ.
- [x] Lệnh admin `/trangthai`. — ✅ trạng thái từng task (✅ ⏳ 🕒 ⏸ 🔁 ❌), lỗi gần nhất, lần chạy tới; không hiện trong menu.

**Tiêu chí hoàn thành:** chạy 10 phiên liên tục không cần can thiệp tay; mọi lỗi được báo.

---

## Giai đoạn 5 — Tổng quan & rủi ro (2–3 tuần) → **Mốc M2**

Giai đoạn mang lại giá trị lớn nhất cho người mới, **chưa cần ML**.

**Đầu việc**
- [x] `features/technical.py`, `features/fundamental.py`, `features/risk.py` (AR §9.6): độ biến động, tháng xấu nhất, VaR 95% 1 tháng quy ra tiền, beta, thanh khoản. — ✅ 08/12/2026 `features/risk.py` (+ `var_backtest`); `features/fundamental.py` (task `build_fundamental` thứ 7 sau BCTC, ~3 phút: EPS, giá trị sổ sách/cp — 1.439 mã có BCTC, 1.186 có EPS dương) → `build_market` tính P/E, P/B từng mã và trung vị ngành (≥ 3 mã có lãi).
- [x] `features/market.py` + `ml/regime.py` bản luật cố định (AR §9.3). — ✅ 08/12/2026: task `build_market` (sau giá + chỉ số, ~1,5 phút): trạng thái thị trường (tăng/giảm/đi ngang/biến động mạnh), độ rộng (% mã trên MA50, giữ trạng thái tối đa 5 phiên cho mã không giao dịch), xếp hạng lợi suất 3 tháng của mã và ngành. 08/12/2026: GIẢM, 28% số mã trên MA50.
- [x] `bot/services/overview.py`: thẻ `/tongquan` (AR §8.2) — xu hướng, thị trường, định giá, tin, rủi ro, “Người mới nên biết”. Mục dự báo hiển thị “đang phát triển”. — ✅ 08/12/2026: mỗi phần độc lập (thiếu dữ liệu phần nào thì bỏ phần đó), đọc các nguồn song song: 1,7–3,3 s khi chưa có cache trên MinIO; tin ưu tiên ✅ trong 30 ngày; nút giải thích thuật ngữ (+3 thuật ngữ: VaR, beta, sụt giảm từ đỉnh). 08/12: thêm P/E, P/B so với TB ngành. 10/12: tin kèm tác động thực tế + lịch sử của loại tin (GĐ 8, `/tacdong`).
- [x] Luật “đèn giao thông” xu hướng và rủi ro — viết thành bảng luật rõ ràng, có test. — ✅ `bot/services/lights.py`. Phân bố 08/12/2026 (1.003 mã còn giao dịch, thị trường giảm): xu hướng 64% tiêu cực / 18% / 18%; rủi ro 65% cao (847 mã < 5 tỷ/phiên), riêng 156 mã ≥ 5 tỷ/phiên: 31% thấp, 60% trung bình, 9% cao.
- [x] `/kiemtra` (AR §8.4). — ✅ 08/12/2026 `bot/services/checklist.py`: thanh khoản, diện cảnh báo, biến động quy ra tiền, lịch sử, tin ✅/⚪, P/E so với ngành, GDKHQ 30 ngày tới + mùa KQKD; công thức cỡ vị thế với con số người dùng nhập (`/kiemtra FPT 2 7`), cảnh báo khi mức cắt lỗ < 2,5 phiên dao động. ~2,4 s.
- [x] Bảng SQLite `users`, `portfolio` + `/danhmuc`: tỉ trọng, tập trung ngành, VaR danh mục, tương quan. — ✅ 08/12/2026 `bot/services/users.py`, `portfolio.py`: tối đa 30 mã; VaR cả danh mục (chuỗi giá trị với khối lượng hiện tại) so với tổng VaR từng mã để thấy lợi ích đa dạng hoá; cặp tương quan ≥ 0,7; cảnh báo > 30% một mã, > 50% một ngành, tương quan TB ≥ 0,5, cần > 5 phiên để bán hết. ~0,6 s cho 5 mã.
- [x] `/thitruong` + task `send_market_summary` 17:15 cho người đăng ký. — ✅ 08/12/2026: trạng thái + lý do, VN30/HNX, số mã tăng/giảm, độ rộng so với 5 phiên trước, 3 ngành mạnh/yếu; `/thitruong dangky|huy`; `bot/broadcast.py` chỉ gửi đúng ngày của phiên (chạy bù hôm sau thì bỏ), người chặn bot tự huỷ đăng ký, ≤ 20 tin/giây. Khối ngoại: chờ pipeline `update_foreign_flow`.
- [x] `/danhmuc phanbo` — chia tỉ trọng theo rủi ro (thêm sau, không có trong kế hoạch gốc). — ✅ 08/12/2026 `ml/allocation.py`, `bot/services/allocation.py`: chia đều / theo 1/dao động / cân bằng rủi ro (ERC, hiệp phương sai Ledoit–Wolf 252 phiên); trần mỗi mã max(25%, 1,5/N), trần ngành 40% (nới tối thiểu bằng chia đôi khi không đủ ngành, mã chưa rõ ngành không tính), áp bằng water-fill 2 tầng; số tiền mỗi mã và lỗ tháng xấu (VaR 95%) của từng cách. Kiểm chứng 2014–2026 (`python -m ml.allocation evaluate`, 200 danh mục ngẫu nhiên 8 mã/năm, cân lại 21 phiên, phí 0,3%): sụt giảm lớn nhất trong năm trung vị −26,0% (đều) / −24,2% (dao động) / −24,3% (cân bằng RR); theo dao động sụt ít hơn chia đều ở 89% danh mục và 13/13 năm. Mức giảm nhỏ (1–4 điểm), cân bằng RR không hơn theo dao động (cổ phiếu VN tương quan cao); 2022 vẫn −68% / −64%.
- [x] `/xoadulieu`. — ✅ 08/12/2026: hỏi lại bằng nút, xoá users + danh mục + theo dõi + cảnh báo đã gửi. Lưu ý: bản sao lưu app.db hằng đêm vẫn còn dữ liệu cũ tới 14 ngày (KEEP_DAYS) rồi tự xoá.

**Tiêu chí hoàn thành**
- 5 người mới (bạn bè, người thân) đọc thẻ `/tongquan` và trả lời được: *“mã này đang xu hướng gì, rủi ro cỡ nào, có tin gì quan trọng”* mà không cần hỏi thêm.
- Rủi ro quy ra tiền kiểm chứng ngược: VaR 95% 1 tháng bị vượt khoảng 5% số tháng trong lịch sử (± sai số hợp lý). — ✅ 08/12/2026 (`features.risk.var_backtest`, 285 mã ngẫu nhiên, 36.107 tháng): **5,43%**; mã ≥ 5 tỷ/phiên 7,96%; vượt dồn vào năm khủng hoảng (2022: 11,6%) → thẻ hiện thêm tháng xấu nhất 1 năm, glossary ghi rõ VaR không phải mức tệ nhất.
- Không tin nhắn nào lọt từ cấm (test tự động).

---

## Giai đoạn 6 — Thời gian thực A: polling (2–3 tuần) → **Mốc M3**

**Đầu việc**
- [ ] `realtime/state.py` (giá mới nhất trong bộ nhớ), `realtime/bus.py` (`asyncio.Queue`), bảng `news_inbox`, `alerts_sent` (AR §4.2–4.3).
- [ ] `realtime/sources/base.py` + `vci_poll.py` (polling 30–60 giây) + `disclosure.py`, SSI news (polling 1–2 phút).
- [ ] `price_collector`, `news_collector`, `news_worker` (dùng lại code GĐ 3); tin ghi vào `news_inbox` trước khi xử lý để không mất khi tiến trình chết.
- [ ] `realtime/health.py`: heartbeat, đo độ trễ, báo admin.
- [ ] `/gia` đọc `realtime/state` trong phiên; áp dụng `PRICE_DELAY_MINUTES` cho người dùng `public` (AR §10.3).
- [ ] `bot/notifier.py` + `/theodoi`, `/botheodoi`: cảnh báo **tin ✅ mới** và biến động giá đơn giản (so với tham chiếu).
- [ ] Chống spam (AR §7.4).

**Tiêu chí hoàn thành**
- Độ trễ tin ✅: từ lúc công bố đến lúc người dùng nhận cảnh báo **< 3 phút** cho ≥ 90% tin (PDF có lớp chữ).
- Chạy 10 phiên liên tục; tự phục hồi sau khi rút mạng giả lập; không cảnh báo trùng.
- Bot hiển thị “dữ liệu trễ” khi nguồn chậm.

**Rủi ro:** polling Vietcap bị chặn hoặc hỏng → GĐ 10 chuyển sang nguồn chính thức; trong lúc chờ, giảm tần suất polling.

---

## Giai đoạn 7 — Hạ tầng đánh giá & nghiên cứu yếu tố (3–4 tuần)

**Tuần 1 — Hạ tầng đánh giá (trước khi có model nào)**
- [x] `ml/common/validation.py`: walk-forward, purging/embargo, khoá holdout 6 tháng. — ✅ 08/12/2026: walk-forward mở rộng theo tháng lịch; purging theo `label_end` (phiên nhãn biết hết), embargo thêm N phiên; holdout = 6 tháng lịch cuối, mẫu có nhãn chạm holdout bị bỏ; `open_holdout` mỗi (model, phiên bản) một lần, có ghi nhật ký; `predict_walk_forward` clone model mỗi fold (scaler chỉ fit trên train).
- [x] `ml/common/metrics.py`: log loss, AUC, Brier, IC, chênh lệch nhóm, độ phủ khoảng, **danh mục mô phỏng sau phí + T+2**. — ✅ 08/12/2026: thêm `per_period`, `beats_share` (cổng ≥ 70% số tháng), `too_good` (AUC > 0,62 / |IC| > 0,15 → nghi rò rỉ). AUC tính **theo fold rồi lấy trung bình** — AUC gộp mọi fold bị lệch (feature ngẫu nhiên ~0,48). Danh mục mô phỏng ở `ml/common/backtest.py`: khớp ở giá đóng cửa phiên sau ngày ra điểm, T+2, không mua được khi trắng bên bán (`can_buy`), lọc GTGD 20 phiên, mã ngừng giao dịch 20 phiên thì bán ở giá cuối; phí 0,15% + trượt giá 0,1% mỗi chiều + thuế bán 0,1%. Chạy thử dữ liệu thật 2015–2026 (1.723 mã, top 10 ≥ 5 tỷ/phiên, cân lại 21 phiên): 4 giây; momentum 12-1 −8,1%/năm (2022: −69%), 10 mã ngẫu nhiên −1,1%/năm (phí cộng dồn 72% vì vòng quay 11 lần/năm), VN-Index +186% cả kỳ — kết quả từng năm đi cùng chiều thị trường, mô phỏng hợp lý. Đây là chạy thử hạ tầng, chưa phải kết luận về yếu tố.
- [x] **Test chống rò rỉ:** feature ngẫu nhiên → AUC ≈ 0,5; cố ý cài feature tương lai → test phải bắt được. — ✅ `tests/ml/`: ngẫu nhiên AUC theo fold 0,495; feature tương lai AUC > 0,8 bị `too_good` gắn cờ; `ml/common/leakage.py` cắt dữ liệu tại vài mốc, tính lại feature, so với bản đầy đủ — bắt được `shift(-k)`, chuẩn hoá cả kỳ, mất dòng; điểm ngày s = lợi suất ngày s+1 không ăn được gì trong mô phỏng.
- [x] Nhật ký nghiên cứu: mọi lần chạy ghi vào `reports/`. — ✅ `ml/common/research_log.py` → `reports/research/log.parquet` (tham số, chỉ số, ghi chú, commit git), `trial_count` để biết đã thử bao nhiêu lần, `write_report` → `reports/research/{tên}/{phiên bản}.md`.
- [x] `ml/common/dataset.py`: gộp giá toàn thị trường thành một bảng dọc (hiện đọc 1.723 file mất ~6 phút) — cần trước khi nghiên cứu yếu tố. — ✅ 08/12/2026: task `build_panel` (sau giá + giá gốc, ~1 phút) → `processed/panel/prices.parquet` (1.723 mã kể cả đã huỷ, 4,55 triệu dòng 2010–2026, 90 MB, kèm cờ trần/sàn); `load_prices` giữ bản sao trên máy theo phiên bản → đọc 1,2 s (lần đầu tải từ MinIO ~65 s). `forward_returns`, `past_returns`, `liquid` tính theo **lịch phiên VN-Index** (mã nghỉ phiên vẫn đếm phiên); `tradable` → `can_buy`/`can_sell` cho backtest. ~182 mã/phiên đạt ≥ 5 tỷ (250 phiên gần nhất). Momentum 12-1 tính lại theo lịch thị trường: −9,4%/năm (trước −8,1% khi đếm theo dòng của từng mã). Sửa kèm: test dùng chung kho dữ liệu của test đầu tiên (`get_storage` được nhớ, conftest chưa xoá).

**Tuần 2–4 — Nghiên cứu yếu tố (AR §9.2)**
- [x] `ml/research/`: công cụ phân nhóm theo yếu tố, báo cáo theo năm. — ✅ 08/12/2026: `python -m ml.research run|list|summary`. Giả thuyết + chiều kỳ vọng viết trong code trước khi chạy (`ml/research/factors.py`); kỳ 21 phiên không chồng lấn, mã ≥ 5 tỷ/phiên, ≥ 30 mã/kỳ, chỉ dữ liệu trước holdout (2013-01 → 2026-07); 5 nhóm, IC, theo năm, hai nửa giai đoạn, top 10 sau phí vs chia đều. Tiêu chí cố định trước: IC > 0 với t ≥ 2, chênh lệch dương ≥ 60% số năm, dương cả hai nửa, top 10 hơn chia đều. Bảng tổng hợp dựng từ nhật ký (không chạy lại = không thêm lần thử). Test: mọi yếu tố qua kiểm tra không nhìn trước (`leakage.py`). Lợi suất tương lai của mã ngừng giao dịch giữa kỳ = bán ở giá cuối (trước đây mẫu bị bỏ → chọn lọc theo kết cục).
- [ ] Kiểm chứng ≥ 10 yếu tố (momentum, đảo chiều, chất lượng, định giá, biến động thấp, thanh khoản, khối ngoại…). Mỗi yếu tố viết giả thuyết **trước** khi chạy. — 08/12/2026 đợt 1, 11 yếu tố giá/thanh khoản (báo cáo `reports/research/summary/20261208-185127.md`): **đạt 2** — `low_vol` (IC 0,109, t 5,7; top 10 +3,2%/năm) và `dist_52w_high` (IC 0,081, t 3,9; top 10 +8,7%/năm, nhưng yếu dần từ 2020, 2023 âm). `max_ret_1m` (t 5,1) và `value_surge` (t 3,6) có IC mạnh nhưng lợi thế nằm ở việc **tránh** nhóm xấu nhất, top 10 không hơn chia đều. Momentum 12-1/6-1/3 tháng, beta thấp, kém thanh khoản: không đạt. Đảo chiều 1 tuần/1 tháng: **ngược giả thuyết** có ý nghĩa (t −3,6 / −1,8) — tức đà ngắn hạn; chỉ được kiểm bằng yếu tố mới đăng ký riêng (là ý tưởng sau khi xem dữ liệu). Mốc so sánh: chia đều mọi mã ≥ 5 tỷ ≈ 0–1%/năm sau phí trong khi VN-Index +11,8%/năm — đã kiểm: không phải lỗi (FPT 23,9%/năm, VCB 18,3% khớp thực tế; nhóm ≥ 5 tỷ chủ yếu là mã vừa/nhỏ đầu cơ). 11 lần thử: hai yếu tố đạt có t > 2,8 (ngưỡng Bonferroni cho 11 phép thử). Đợt 2 (08/12/2026, 9 yếu tố từ BCTC, giai đoạn 2019-07 → 2026-07, báo cáo `reports/research/summary/20261208-190522.md`): **không yếu tố nào đạt**. `ep` có IC 0,073 (t 4,6), lợi suất tăng đều từ nhóm 1 đến nhóm 5 (+0,18% → +1,99%/kỳ), dương 7/8 năm — nhưng top 10 E/P chỉ +3,4%/năm so với chia đều +6,2% (10 mã E/P cao nhất hay là lợi nhuận đột biến/bẫy giá trị); `ep_sector` (t 3,7) và `roe` (t 2,6) cùng tình trạng. `bp`, `sp`, `gross_margin`, `low_leverage`, `earnings_stability`, `sue`: không có tín hiệu. BCTC theo thời điểm: `ml/research/fundamentals.py` (task `build_fundamental_pit` thứ 7) — 1.232 mã, 38.168 quý; mỗi số liệu dùng từ phiên sau ngày công bố muộn nhất của các quý tham gia tính (trễ trung vị 33 ngày sau cuối kỳ); vốn hoá tự tính = giá gốc cuối kỳ × số cổ phiếu, trượt theo giá điều chỉnh (marketCap/pe của nguồn lệch > 2% ở hầu hết các kỳ nên không dùng). Kiểm tra: P/E VNM cuối 2020 = 20,5, HPG cuối 2022 = 5,8, trung vị thị trường cuối 2021 = 22,5 / cuối 2022 = 9,5. Còn: khối ngoại (chưa có dữ liệu); quyết định có thêm tiêu chí danh mục theo nhóm (thay vì chỉ top 10) cho các đợt sau hay không.
- [x] `features/factors.py` cho các yếu tố đạt. — ✅ 08/12/2026: không cần file riêng — `low_vol` (`vol60`) và `dist_52w_high` đã tính mỗi ngày trong `features/market.py` (`signal_metrics`), có test khớp với định nghĩa ở `ml/research/factors.py`.
- [x] Đưa kết quả nghiên cứu vào bot (làm trước `/xephang`: tín hiệu nằm chủ yếu ở việc **tránh** nhóm xấu). — ✅ 08/12/2026: `bot/services/signals.py` + `features/market.py` (`bad_pct_*` tính mỗi ngày trong `build_market`): 5 dấu hiệu (dao động 60 phiên, xa đỉnh 52 tuần, E/P thấp/lỗ, GTGD tăng vọt, phiên tăng đột biến) — mã thuộc 20% xấu nhất của nhóm ≥ 5 tỷ/phiên; `/kiemtra` mục “Thống kê” (1–2 dấu hiệu ⚠️, ≥ 3 ❌), `/tongquan` một câu “Người mới nên biết” kèm lợi suất lịch sử của nhóm; thuật ngữ `dauhieu`. Test: chỉ số hiển thị tính giống hệt yếu tố đã nghiên cứu. Ngày 08/12/2026: 156 mã trong nhóm — 61 không có dấu hiệu, 51 có 1, 28 có 2, 16 có ≥ 3.
- [x] `ml/ranking.py` bản 0: trung bình chuẩn hoá các yếu tố đạt → `/xephang` (gắn nhãn “thử nghiệm” cho tới khi qua cổng). — ✅ 08/12/2026: điểm = trung bình đều thứ hạng % của `low_vol` và `dist_52w_high` trong nhóm ≥ 5 tỷ/phiên (cách kết hợp cố định trước khi chạy, 1 lần thử, nhật ký `model/ranking_v0`). Cùng một công thức cho lịch sử (`scores`) và ảnh chụp hằng ngày (`add_score` trong `build_market` → cột `score_v0`, `score_rank`); test: hai bên trùng nhau, không nhìn trước. Kiểm chứng 2013-01 → 2026-07 (`python -m ml.ranking evaluate`, báo cáo `reports/research/ranking_v0/20261208-205841.md`): qua cả 4 tiêu chí yếu tố — IC 0,116 (t 5,4), nhóm 1 → 5: −1,11% → +1,68%/kỳ; top 10 giữ 21 phiên **+15,7%/năm** sau phí (Sharpe 1,0, sụt tối đa −28,7%) so với chia đều +0,3%, VN-Index +11,8% (chỉ số giá); hơn VN-Index 10/14 năm, kém ở 2013, 2016, 2023, 2025. **Cân lại mỗi tuần chỉ +7,3%/năm** (vòng quay 12 lần/năm, phí ăn mất phần lớn; từng yếu tố riêng: `low_vol` +1,3%, `dist_52w_high` +4,2%) → hiển thị kết quả giữ 1 tháng, nói rõ đổi mỗi tuần kém hơn. `/xephang [ngành]`: top 10, mỗi mã kèm dao động, khoảng cách tới đỉnh 52 tuần, dấu hiệu thống kê; thuật ngữ `xephang`. Ngày 08/12/2026: 156 mã được xếp; top 10 nghiêng về mã dao động thấp ngành thực phẩm, nhiều mã có dấu hiệu E/P thấp. **Holdout** (mở một lần 08/12/2026, tiêu chí commit trước khi mở — 7768006; báo cáo `reports/research/ranking_v0_holdout/20261208-212505.md`): **đạt** — 5 kỳ 07–12/2026, IC TB 0,181 (4/5 kỳ dương), top 10 giữ 21 phiên +2,9% so với chia đều −6,9%, VN-Index −12,0%; cân lại mỗi tuần −0,1%. Chỉ một giai đoạn thị trường giảm (yếu tố dao động thấp có lợi), kỳ duy nhất thị trường hồi (08/2026) IC âm → chưa đủ để kết luận; /xephang hiển thị kèm câu này. **Theo dõi thật:** `build_market` lưu cả bảng mỗi phiên → `predictions/ranking_v0/<ngày>.parquet` (bắt đầu 08/12/2026); `python -m ml.ranking track` đo top 10 vs mọi mã đã xếp vs VN-Index (mua phiên sau, giữ 21 phiên, sau phí) — nền cho `/hieuqua`.

**Tiêu chí hoàn thành**
- Hạ tầng đánh giá có test và bắt được rò rỉ cố ý.
- Báo cáo yếu tố cho ≥ 10 yếu tố, kể cả yếu tố **không** đạt.
- Danh mục mô phỏng “top 10 theo xếp hạng bản 0, cân lại mỗi tuần, sau phí” có kết quả theo từng năm. — ✅ 08/12/2026 (+7,3%/năm; giữ 1 tháng +15,7%/năm).

**Rủi ro:** không yếu tố nào đạt trên dữ liệu Việt Nam → kiểm tra lại dữ liệu (điều chỉnh giá, survivorship), rồi mới kết luận. Kết quả “không có gì” cũng là kết quả hợp lệ và quan trọng.

---

## Giai đoạn 8 — Tác động tin tức (3–4 tuần)

**Đầu việc**
- [x] `ml/event/event_study.py` (AR §9.7) + test trên dữ liệu giả có tác động biết trước. — ✅ 08/12/2026: β 120 phiên kết thúc 10 phiên trước ngày 0, AR = r − β·r_VNI, CAR [−5,−1] [0] [0,+1] [0,+3] [0,+5] [0,+20], CAR_z, GTGD bất thường, `truncated` (trần/sàn trong [0,+3]), `n_same_day`; ngày 0 theo lịch phiên VN-Index (tin từ 14:45 / ngày nghỉ → phiên sau); tính bằng tổng tích luỹ. Test: không nhiễu → CAR đúng tuyệt đối; 960 tin có nhiễu, cài +3% → sai số trung bình < 0,1% (tiêu chí GĐ 8); thiếu dữ liệu, huỷ niêm yết, chưa đủ phiên → trống. Chạy toàn bộ: 364.985 tin (bỏ `auto`, `warrant`) → 336.668 có CAR[0,+3], ~2 phút → `features/events/news_car.parquet`. Sơ bộ theo loại (tin không trùng ngày, chưa lọc thanh khoản, chưa theo độ lớn): `trading_status` −0,68% [0,+3] / −2,0% [0,+20] (hợp lý); `dividend_cash` +1,35% / +2,6% và `dividend_stock` +0,96% (dương, cả trước tin +0,9–1,0% — cần kiểm tra ở bước 3: lệch do mã kém thanh khoản hay do điều chỉnh giá quanh ngày GDKHQ); `issuance` +0,29% (gộp phát hành quyền mua/ESOP/riêng lẻ — cần độ lớn pha loãng mới kiểm được tiêu chí “pha loãng lớn → âm”); `earnings` +0,07% (gộp tin tốt/xấu — cần % tăng trưởng). Trung bình dương nhưng trung vị ≈ 0 và tỉ lệ dương < 50% ở hầu hết loại: lệch phải do mã nhỏ → bước 3 phải lọc thanh khoản và dùng trung vị.
- [ ] `pipelines/news_classify.py` v1 (luật) → gán nhãn tay ~300 tin → v2 (LLM) nếu tốt hơn. — 08/12/2026: phân loại v1 = luật từ khoá có sẵn (`pipelines/news_types.py`); `python -m pipelines.news_audit sample` → `reports/labels/news_types_20261208_seed0.xlsx` (300 tin, mỗi loại ≥ 8, có danh sách thả xuống); **chờ duyệt tay**, rồi `score` (độ chính xác theo tỉ lệ thật). Lỗi đã thấy khi xem mẫu: “… trả cổ tức bằng cổ phiếu” / “phát hành CP để trả cổ tức” bị xếp `dividend_cash`; `issuance` lẫn tin trái phiếu, niêm yết bổ sung. Sửa luật sau khi chấm → đo lại bằng mẫu mới (seed khác).
- [x] Độ lớn sự kiện từ dữ liệu có cấu trúc (`ml/event/magnitude.py` → `features/events/structured.parquet`, 75.541 sự kiện từ 2015) — ✅ 08/12/2026: KQKD theo ngày công bố BCTC (`sue`, tăng trưởng LN 4 quý), sự kiện quyền theo ngày công bố (tỉ suất cổ tức trên giá gốc, tỉ lệ, chiết khấu quyền mua), giao dịch nội bộ từ tiêu đề (chiều, đăng ký/đã làm, % cổ phiếu — đọc được ~50% tin HNX; tin HOSE “Báo cáo kết quả giao dịch của người nội bộ X” không ghi chiều). **Kiểm tra hợp lý — đạt** (mã ≥ 1 tỷ/phiên, CAR[0,+3]): KQKD theo `sue` tăng đều −0,89% (≤ −2) → +1,04% (> 2), [0,+20] tới +2,95% (trôi giá sau KQKD); quyền mua (pha loãng) âm −0,6…−0,7%, [0,+20] tới −2,2% khi tỉ lệ ≥ 60% (trừ chiết khấu > 60% — gần như cổ phiếu thưởng — dương); nội bộ đăng ký mua +1,06%, đăng ký bán −0,74% ([0,+20] −3,0%), bán càng nhiều càng âm (−0,27% → −0,87%); cổ tức tiền tỉ suất càng cao càng dương (+0,06% → +1,12%), nhưng giá đã chạy trước tin tới +3,6% (tỉ suất ≥ 7%) — ngày công bố là thông báo chốt quyền, cổ tức thường đã biết từ ĐHCĐ. Nhiều ô < 30 sự kiện (cổ tức cổ phiếu ≥ 30%, quyền mua tỉ lệ < 10%) → bước 3 gộp nhóm, báo “chưa đủ dữ liệu”.
- [x] `ml/event/stats.py` → `event_stats.parquet`. — ✅ 09/12/2026: bảng dài loại × độ lớn × thanh khoản (1–5 tỷ / ≥ 5 tỷ / tất cả; thay cho vốn hoá — chưa có vốn hoá theo ngày cho mọi tin) × cửa sổ (`m5_m1`, `0_1`, `0_3`, `0_20`): n, số ngày, TB, trung vị, % dương, khoảng tin cậy 95% bootstrap **theo cụm ngày 0** (sự kiện cùng ngày tương quan — test: khoảng rộng gấp > 3 lần lấy mẫu độc lập), GTGD bất thường, tỉ lệ chạm trần/sàn; `enough` = n ≥ 30 (bot lùi về dòng cả loại). Ranh giới nhóm độ lớn khai báo một chỗ (`DIMS`), `bucket_of` cho bot tra cùng ranh giới. Task `rebuild_event_stats` CN 03:00 (`--rebuild`: event study + độ lớn + thống kê, ~7 phút). Kèm: `MinioStorage.read_bytes` thử lại 3 lần khi đứt giữa lúc đọc (đọc ~1.700 file tin song song bị hết thời gian chờ 2 lần liền). Kết quả 09/12/2026 (864 dòng, 747 đủ dữ liệu), CAR[0,+3] mã ≥ 1 tỷ: KQKD `sue` ≤ −2 −0,89% → > 2 +1,04% (khoảng tin cậy không chứa 0 ở hai đầu); nội bộ đăng ký mua +1,06% [0,58; 1,48], đăng ký bán −0,74%; quyền mua −0,79%; cổ tức tiền ≥ 7% +1,12%; tin `trading_status` −2,0%. **Lưu ý khi hiển thị:** trung vị âm ~−0,3…−0,5% ở gần như mọi loại, kể cả `admin` (TB −0,31%) — mã vừa/nhỏ kém VN-Index giai đoạn này, mô hình thị trường không trừ hết → `/tacdong` nên so với mức nền này, không so với 0.
- [ ] `/tacdong`; dòng “Tin gần đây” trong `/tongquan` kèm tác động; cảnh báo tin ✅ kèm tác động lịch sử của loại tin. — 10/12/2026 xong hai phần đầu (`bot/services/impact.py`, `bot/handlers/tacdong.py`): sự kiện 120 ngày của mã, **phản ứng thực tế tính ngay lúc hỏi** (event study trên giá của riêng mã, không chờ bảng tuần — tin hôm qua cũng có; CAR[0,+3], chưa đủ phiên thì [0,+1]/[0,0]; ghi rõ khi trùng phiên với tin khác) + lịch sử từ `event_stats` (cùng nhóm độ lớn và thanh khoản nếu n ≥ 30, không thì lùi về cả loại / mọi thanh khoản). Sự kiện có độ lớn dựng bằng chính các hàm của `ml/event/magnitude.py` (KQKD theo BCTC, sự kiện quyền, nội bộ đọc được tiêu đề); tin trùng sự kiện (cùng loại, ngày công bố lệch ≤ 1 ngày — BCTC không có giờ còn tin về nó đăng sau 14:45) bị bỏ. So với **mức nền tin hành chính** (−0,3…−0,4%), “cao/thấp hơn tin thường” chỉ khi khoảng tin cậy không chứa mức nền. `/tongquan`: dòng ↳ dưới tin gần đây (+~0 s khi có cache, chạy song song). ~2 s/mã khi chưa có cache. Còn: cảnh báo tin ✅ (chờ GĐ 6 `bot/notifier.py`).
- [ ] Yếu tố “bất ngờ KQKD” đưa vào nghiên cứu yếu tố (GĐ 7).

**Tiêu chí hoàn thành**
- Event study sai số < 0,1% trên dữ liệu giả.
- Phân loại ≥ 90% đúng trên 300 tin.
- ≥ 8 loại sự kiện có n ≥ 30.
- **Kiểm tra hợp lý:** KQKD tăng trưởng mạnh → CAR trung bình dương; phát hành pha loãng lớn → âm. Ngược lại → lỗi dữ liệu.

---

## Giai đoạn 9 — Dự báo đa khung (5–7 tuần) → **Mốc M4**

Làm **lần lượt từng khung**; mỗi khung phải qua cổng go/no-go (AR §9.1) trước khi hiển thị.

**Bước 1 — Khung 1 tháng (2 tuần)**
- [ ] `ml/forecast/`: dataset, LightGBM LambdaRank + quantile, features từ yếu tố đã kiểm chứng.
- [ ] So với baseline “momentum 12-1” và xếp hạng bản 0.
- [ ] Qua cổng → `ml/ranking.py` chuyển sang dùng model; `/xephang` bỏ nhãn “thử nghiệm”.

**Bước 2 — Khung 1 tuần (2 tuần)**
- [ ] LightGBM 3 lớp + quantile; thêm feature trạng thái thị trường, tin tức (GĐ 8).
- [ ] Hiệu chỉnh xác suất (isotonic) + hiệu chỉnh khoảng (conformal); ngưỡng từ chối.

**Bước 3 — Khung 1 phiên (1–2 tuần)**
- [ ] Cùng hạ tầng; feature đặc thù ngắn hạn (trần/sàn, T+2, đáo hạn phái sinh).
- [ ] **Chấp nhận khả năng không qua cổng** — khi đó `/tongquan` hiển thị “không có tín hiệu rõ” cho khung này.

**Bước 4 — Đưa lên bot (1 tuần)**
- [ ] Task `predict_all_horizons` 17:00 → `predictions/`; `evaluate_predictions` 15:45.
- [ ] `/dubao` (alias `/ngaymai`), mục dự báo trong `/tongquan`, SHAP → câu chữ.
- [ ] **`/hieuqua` công khai** (AR §9.9) + cầu dao tự ngắt.
- [ ] Chạy “thử trên giấy” **20 phiên** trước khi mở cho người dùng.

**Tiêu chí hoàn thành**
- Mỗi khung được hiển thị đều có báo cáo go/no-go trong `reports/models/`.
- Thử trên giấy 20 phiên: chỉ số thực tế > ngẫu nhiên và không thấp hơn backtest quá một nửa.
- Khoảng 80% chứa 75–85% kết quả thực tế.

**Mục tiêu hợp lý:** 1 tháng IC 0,03–0,08; 1 tuần AUC 0,54–0,58; 1 phiên AUC 0,52–0,56. **Cao hơn nhiều = nghi rò rỉ.**

---

## Giai đoạn 10 — Thời gian thực B: streaming (2–3 tuần)

**Đầu việc**
- [ ] Đăng ký và đọc điều khoản API chính thức (SSI FastConnect Data hoặc DNSE).
- [ ] `realtime/sources/ssi_fc.py` (hoặc `dnse.py`): streaming, reconnect, lấp khoảng trống bằng snapshot.
- [ ] Chuyển nguồn dự phòng tự động sang polling khi nguồn chính lỗi > 5 phút.
- [ ] `bar_aggregator` → `bars_1m` (SQLite, giữ 10 phiên); `archive_intraday` 15:30 dồn sang Parquet.
- [ ] Cảnh báo đầy đủ (AR §7.4): biến động theo độ biến động riêng của mã, trần/sàn, **khối lượng bất thường cùng khung giờ**, thị trường.
- [ ] Event study trong phiên (phản ứng 30/60 phút sau tin).
- [ ] Đối soát cuối ngày realtime ↔ EOD.

**Tiêu chí hoàn thành**
- Độ trễ giá trung vị < 5 giây (nguồn → bộ nhớ).
- Đối soát cuối ngày lệch giá đóng cửa = 0 cho ≥ 99% mã.
- Tỉ lệ cảnh báo khối lượng “có ý nghĩa” (kiểm tay 50 cảnh báo) ≥ 70%.

---

## Giai đoạn 11 — Vận hành & nâng cao (liên tục)

- [ ] **Pháp lý:** hỏi luật sư trước khi mở công khai hoặc thu phí; thoả thuận dữ liệu giá nếu muốn bỏ trễ 15 phút (AR §10).
- [ ] Chạy 24/7: máy cá nhân, hoặc (tuỳ chọn trả phí) VPS nhỏ; vẫn một tiến trình, long polling, sao lưu hằng đêm. Chỉ chuyển sang Redis/PostgreSQL khi gặp dấu hiệu ở AR §2.4.
- [ ] Giám sát: dashboard độ trễ, lỗi, số người dùng, chất lượng dự báo.
- [ ] `/tuongtu` (AR §9.8).
- [ ] Hỏi đáp tự do bằng LLM, chỉ dựa trên dữ liệu trong hệ thống, kèm nguồn, qua `wording.py`.
- [ ] Nâng cấp thuật toán theo AR §9.10 — mỗi nâng cấp phải qua cổng đánh giá.

---

## Rủi ro chung

| Rủi ro | Ảnh hưởng | Cách giảm |
|---|---|---|
| Rò rỉ dữ liệu tương lai | Backtest đẹp, thực tế sai | Hạ tầng đánh giá trước model, test rò rỉ, holdout khoá, `received_at`, ghi mọi dự báo |
| Không yếu tố/model nào qua cổng | Không có dự báo để hiển thị | Sản phẩm vẫn có giá trị nhờ tổng quan + rủi ro + cảnh báo (M2, M3) |
| Nguồn dữ liệu đổi API / chặn | Pipeline, realtime dừng | Adapter chung, nhiều nguồn dự phòng, cảnh báo admin |
| Phân phối dữ liệu giá không phép | Pháp lý | Giá trễ 15 phút cho công chúng; thoả thuận nếu cần realtime |
| Bị hiểu là tư vấn đầu tư | Pháp lý, uy tín | `wording.py`, từ cấm, miễn trừ, không cá nhân hoá, hỏi luật sư |
| OCR sai số liệu | Phân loại sự kiện sai | Đối chiếu BCTC, `extract_quality`, hạ tier |
| Thị trường đổi trạng thái | Model suy giảm | Feature trạng thái thị trường, retrain hằng tuần, cầu dao tự ngắt |
| Spam cảnh báo | Người dùng tắt bot | Chống spam, ngưỡng theo độ biến động riêng, giới hạn/ngày |
| Bí mật bị lộ lần nữa | Mất dữ liệu | `.env`, pre-commit hook, không mở cổng nào ra internet |
| Ổ đĩa hỏng / mất máy | Mất dữ liệu người dùng, dự báo, model | Sao lưu hằng đêm sang ổ khác/MinIO; `raw/` tải lại được |
| Một tiến trình: job nặng làm bot chậm | Trải nghiệm kém | Task nặng chạy trong tiến trình con; đo thời gian phản hồi bot |

---

## Định nghĩa “xong” cho mọi đầu việc

1. Code nằm đúng module theo ARCHITECTURE, không import từ `legacy/`.
2. Có test; `pytest` xanh.
3. Không có `print`, không có đường dẫn hoặc cấu hình viết cứng.
4. Pipeline và bộ xử lý realtime chạy lại được (idempotent).
5. Tin nhắn bot qua kiểm tra `wording.py`.
6. Riêng model: có báo cáo walk-forward + go/no-go trong `reports/`.
