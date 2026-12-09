# Kiến trúc hệ thống — Finance Chatbot

Tài liệu này mô tả thiết kế mục tiêu của dự án sau khi tái cấu trúc. Đọc hết trước khi viết module mới; khi thay đổi thiết kế, cập nhật tài liệu này trong cùng commit.
Kế hoạch triển khai theo giai đoạn: [PROJECT_PLAN.md](PROJECT_PLAN.md).

---

## 1. Mục tiêu & nguyên tắc

**Sản phẩm:** một bot Telegram giúp nhà đầu tư — **đặc biệt là người mới** — có **cái nhìn tổng quan** về một mã cổ phiếu và thị trường, kèm **dự báo xác suất** nhiều khung thời gian, **cảnh báo gần thời gian thực**, và giải thích bằng ngôn ngữ dễ hiểu.

**Ba trụ cột:**

| Trụ cột | Người dùng nhận được | Lệnh chính |
|---|---|---|
| Tổng quan | Một thẻ tóm tắt: xu hướng, dự báo, định giá, tin, rủi ro quy ra tiền | `/tongquan`, `/thitruong` |
| Dự báo | Xác suất + khoảng giá cho 1 phiên / 1 tuần / 1 tháng, kèm độ chính xác thực tế | `/dubao`, `/xephang` |
| Theo dõi | Cảnh báo giá, khối lượng, tin chính thức mới trong vòng ~1 phút | `/theodoi` |

**Nguyên tắc thiết kế:**

1. **Một nguồn sự thật cho cấu hình** — chỉ `core/config.py` đọc `.env`.
2. **Một quy ước đường dẫn dữ liệu** — chỉ `core/paths.py` sinh đường dẫn file dữ liệu.
3. **Một cửa cho mỗi kho** — `core/storage.py` (file Parquet/JSON: ổ local, tuỳ chọn MinIO), `core/db.py` (SQLite).
4. **Bot không bao giờ gọi API bên ngoài khi người dùng hỏi** — bot chỉ đọc trạng thái trong phiên (`realtime/state.py`), SQLite và dữ liệu đã xử lý (`data/`). Thu thập dữ liệu là việc của pipeline, collector.
5. **Raw là bất biến** — dữ liệu thô lưu đúng như nguồn trả về; mọi làm sạch ghi sang vùng `processed/`.
6. **Pipeline idempotent** — chạy lại bao nhiêu lần cũng cho cùng kết quả, không nhân đôi dữ liệu.
7. **Dự báo phải có bằng chứng** — mọi dự báo hiển thị kèm độ chính xác **thực tế** đã đo được; model chưa qua cổng đánh giá thì không hiển thị.
8. **Rủi ro trước, cơ hội sau** — với người mới, mọi thẻ thông tin hiển thị rủi ro (quy ra tiền) ngang hàng với dự báo.
9. **Thông tin, không phải khuyến nghị** — không dùng từ “mua / bán / nên vào”, không cá nhân hoá lời khuyên (mục 10).
10. **Gọn trước, mở rộng sau** — một người, 0 đồng: một máy, một tiến trình, không server cơ sở dữ liệu; chỉ nâng cấp khi có số đo cho thấy cần (mục 2.4).

---

## 2. Tổng quan

### 2.1 Sơ đồ

```
 NGUỒN: Vietcap API công khai (giá EOD, bảng giá) · SSI, HOSE, HNX, UBCKNN (tin + PDF, BCTC)
            │ cuối ngày                          │ trong phiên
            ▼                                    ▼
 ┌─ MỘT TIẾN TRÌNH: python -m app.main (asyncio) ──────────────────────────
 │
 │  jobs/ (APScheduler)                   realtime/
 │  pipelines → features → ml             collectors
 │  (OCR hàng loạt, train chạy              ├─► state: giá mới nhất (RAM)
 │   trong tiến trình con)                  └─► hàng đợi asyncio
 │        │                                       ├─► news_worker
 │        │                                       ├─► bar_aggregator
 │        │                                       └─► alert_engine
 │        ▼                                             │
 │  data/**/*.parquet (DuckDB truy vấn)      data/app.db (SQLite)
 │  raw · processed · features ·             người dùng · theo dõi · danh mục
 │  predictions · models                     hộp thư tin · nến 1 phút · cảnh báo
 │        │                                             │
 │        └────────────► bot/ (handlers → services) ◄───┘
 │                       notifier: gửi cảnh báo có điều tiết tốc độ
 └──────────────────────────────────┬──────────────────────────────────────
                                    ▼
                            Người dùng Telegram

 Tuỳ chọn: sao lưu data/ hằng đêm sang ổ khác hoặc MinIO.
```

### 2.2 Lưu trữ gọn — không cần server cơ sở dữ liệu

Dự án do **một người** làm và vận hành, mục tiêu **0 đồng**, nên mọi thứ chạy trên một máy, không cần Docker, Redis hay PostgreSQL:

| Loại dữ liệu | Công nghệ | Chứa gì | Thời gian giữ |
|---|---|---|---|
| Trong phiên | Bộ nhớ của tiến trình (`realtime/state.py`, `realtime/bus.py`) | Giá mới nhất mỗi mã, ảnh chụp bảng giá, hàng đợi tick/tin/cảnh báo | Trong ngày; mất khi khởi động lại → lấy snapshot mới |
| Ứng dụng | SQLite `data/app.db` (chế độ WAL) | Người dùng, theo dõi, danh mục, cảnh báo đã gửi, hộp thư tin, nến 1 phút, lịch sử chạy job | Nến 1 phút: 10 phiên rồi dồn sang Parquet; còn lại vĩnh viễn |
| Lịch sử & phân tích | File Parquet trong `data/`, đọc bằng pandas / DuckDB | Giá, chỉ số, tin, BCTC, features, dự báo, model | Vĩnh viễn |
| Sao lưu (tuỳ chọn) | Ổ ngoài hoặc MinIO | Bản sao `data/` | — |

### 2.3 Một tiến trình

`python -m app.main` chạy chung **một vòng lặp asyncio**: bot (long polling), lịch cuối ngày (APScheduler `AsyncIOScheduler`) và các collector trong phiên.

- Việc nặng CPU (OCR hàng loạt, tính features toàn thị trường, train) chạy trong **tiến trình con** (`ProcessPoolExecutor`, hoặc `python -m jobs.run <task>`), để bot không bị đứng.
- Khi phát triển có thể chạy riêng từng phần: `python -m app.main --only bot|jobs|realtime`.
- Tiến trình chết thì Task Scheduler (Windows), NSSM hoặc systemd tự chạy lại. Trạng thái quan trọng đã nằm trong SQLite/Parquet nên chỉ mất giá trong RAM, và giá được lấy lại bằng snapshot.

### 2.4 Khi nào mới nâng cấp

Chỉ nâng cấp khi **có số đo** cho thấy cần:

| Dấu hiệu | Nâng cấp |
|---|---|
| Nhiều tiến trình/máy cùng ghi; lỗi `database is locked` thường xuyên | SQLite → PostgreSQL |
| Cần chia sẻ giá trong phiên giữa nhiều tiến trình, hàng đợi khối lượng lớn | Bộ nhớ + `asyncio.Queue` → Redis Streams |
| `data/` > vài trăm GB hoặc nhiều máy cùng đọc | Ổ local → MinIO/S3 làm kho chính (`STORAGE_BACKEND=minio`) |
| Bot chậm khi job chạy, > vài trăm người dùng hoạt động | Tách bot và jobs thành 2 tiến trình |

Code viết sau interface (`core/storage.py`, `core/db.py`, `realtime/bus.py`), nên khi nâng cấp chỉ phải thay phần bên trong.

---

## 3. Cấu trúc module

```
app/
  main.py          # MỘT tiến trình: bot + lịch jobs + realtime trên cùng vòng lặp asyncio (mục 2.3)

core/
  config.py        # Settings (pydantic-settings) — đọc .env một lần
  storage.py       # read/write parquet & json, exists, list — backend local (mặc định) hoặc minio
  db.py            # SQLite (WAL) + chạy migrations
  migrations/      # 001_init.sql, 002_....sql
  paths.py         # đường dẫn dữ liệu: price_raw(ticker), price_processed(ticker), ...
  tickers.py       # danh mục mã + ngành (đọc config/tickers.yaml)
  calendar.py      # ngày giao dịch, ngày lễ, giờ phiên (ATO/liên tục/ATC)
  log.py

pipelines/                 # CUỐI NGÀY
  prices.py        # OHLCV (Vietcap, đã điều chỉnh) → processed/prices
  indices.py       # VN-Index, VN30, chỉ số ngành
  foreign_flow.py  # giao dịch khối ngoại (nếu nguồn có)
  news.py          # SSI + công bố thông tin → dedup → processed/news
  news_pdf.py      # tải PDF → trích xuất (text / OCR) → processed/news_pdf
  financials.py    # BCTC → chuẩn hoá, kèm ngày công bố
  corporate_actions.py  # sự kiện quyền, niêm yết, chuyển sàn (Vietcap IQ) → processed/corporate_actions
  unadjusted.py    # dựng lại giá gốc + cờ trần/sàn → processed/prices_unadjusted
  cleaning/
    price_cleaner.py · text_cleaner.py · pdf_extractor.py
  credibility.py   # độ tin cậy nguồn tin (mục 6)
  news_classify.py # phân loại sự kiện + trích con số → processed/news_events

sources/                   # client gọi API bên ngoài — dùng chung cho pipelines và realtime
  vci.py           # Vietcap: nến OHLCV (nhiều mã/lần), danh sách mã theo nhóm (VN30, HOSE...)

realtime/                  # TRONG PHIÊN (mục 7)
  main.py          # khởi động các thành phần theo lịch phiên (được app/main.py gọi)
  state.py         # giá mới nhất, bảng giá, health — trong bộ nhớ
  bus.py           # các asyncio.Queue: ticks, news, alerts
  sources/         # adapter cho từng nguồn — cùng một interface
    base.py        # PriceSource, NewsSource (abstract)
    vci_poll.py    # polling bảng giá Vietcap (dùng sources/vci.py)
    ssi_fc.py      # SSI FastConnect Data (streaming)
    dnse.py
    disclosure.py  # công bố thông tin HOSE/HNX/UBCKNN
  price_collector.py
  news_collector.py
  bar_aggregator.py  # tick → nến 1 phút → SQLite
  alert_engine.py    # luật cảnh báo, chống spam
  news_worker.py     # tin mới → PDF → phân loại → tier → đẩy cảnh báo
  health.py          # heartbeat, đo độ trễ, báo admin

features/
  technical.py     # RSI, MA, MACD, Bollinger, ATR, volume ratio
  fundamental.py   # P/E, P/B, ROE, tăng trưởng (chỉ dùng sau ngày công bố)
  factors.py       # momentum, chất lượng, định giá, biến động thấp… (mục 9.2)
  market.py        # độ rộng thị trường, trạng thái thị trường
  risk.py          # độ biến động, drawdown, VaR quy ra tiền (mục 9.6)
  build.py         # ghép bảng features theo (ticker, date)

ml/
  common/
    validation.py  # walk-forward, purging/embargo, khoá holdout (mục 9.1)
    metrics.py     # log loss, Brier, AUC theo fold, IC, chênh lệch nhóm, độ phủ khoảng
    backtest.py    # danh mục mô phỏng sau phí, T+2, lọc thanh khoản
    leakage.py     # kiểm tra feature không đổi khi thêm dữ liệu tương lai
    research_log.py # nhật ký mọi lần chạy → reports/research/log.parquet
    dataset.py     # panel giá toàn thị trường, lợi suất tương lai/quá khứ theo lịch phiên, universe thanh khoản
    calibration.py · registry.py
  research/        # nghiên cứu yếu tố (mục 9.2): engine.py (chạy + tiêu chí + báo cáo), factors.py (giả thuyết), __main__ (CLI)
  regime.py        # trạng thái thị trường (mục 9.3)
  forecast/        # dự báo đa khung thời gian (mục 9.4)
    horizons.py    # định nghĩa 1 phiên / 1 tuần / 1 tháng
    train.py · predict.py · explain.py (SHAP)
  ranking.py       # điểm tổng hợp & xếp hạng (mục 9.5) → /xephang
  event/           # tác động tin tức (mục 9.7)
    event_study.py · stats.py · impact_model.py
  similarity.py    # mã tương tự → /tuongtu
  monitoring.py    # đo hiệu quả thực tế, cầu dao tự ngắt (mục 9.9)

bot/
  main.py
  handlers/        # mỗi lệnh một file
  services/        # logic tổng hợp — không import telegram
    overview.py    # ghép thẻ /tongquan
    market.py · forecast.py · risk.py · portfolio.py · news.py · watch.py
  glossary.py      # từ điển thuật ngữ cho nút “Giải thích”
  wording.py       # câu chữ chuẩn, dòng miễn trừ, kiểm tra từ cấm (mục 10)
  formatting.py · charts.py · cache.py
  notifier.py      # đọc hàng đợi cảnh báo → gửi Telegram có giới hạn tốc độ

jobs/
  scheduler.py     # đăng ký task vào AsyncIOScheduler (mục 5.2)
  tasks.py
  run.py           # python -m jobs.run <task> — chạy tay hoặc chạy trong tiến trình con

tests/             # pytest, mirror cấu trúc thư mục trên
legacy/            # code cũ — chỉ để tham khảo, không import
```

**Quy tắc phụ thuộc** (mũi tên = được phép import):

```
app ──▶ bot, jobs, realtime
bot ──▶ services ──▶ core
jobs ──▶ pipelines, features, ml ──▶ core
pipelines, realtime/sources ──▶ sources ──▶ core
realtime ──▶ pipelines (credibility, news_classify, pdf_extractor), core
```

- `core` không import module nào khác trong dự án.
- `bot` không import `pipelines` hay `realtime/sources` (bot không tự lấy dữ liệu).
- `bot/services` không import `telegram` → test được mà không cần Telegram.
- Logic xử lý tin (PDF, độ tin cậy, phân loại) viết **một lần** trong `pipelines/`, dùng chung cho cả cuối ngày và trong phiên.

---

## 4. Quy ước lưu trữ dữ liệu

### 4.1 Kho file Parquet (`data/`)

Mặc định nằm trong thư mục `data/` trên máy (biến `DATA_DIR`; **không commit**). `core/storage.py` có hai backend chung một interface: `local` (mặc định) và `minio` (tuỳ chọn, `STORAGE_BACKEND=minio`). Đường dẫn chỉ được sinh từ `core/paths.py` và giống nhau ở cả hai backend:

```
raw/                                    # dữ liệu gốc, bất biến
  prices/{TICKER}/{YYYY-MM-DD}.parquet
  intraday/{YYYY-MM-DD}/bars_1m.parquet # nến 1 phút dồn từ SQLite lúc 15:30
  news/ssi/{TICKER}/{YYYY-MM-DD}.json
  news/disclosure/{exchange}/{YYYY-MM-DD}.json
  news/pdf/{TICKER}/{news_id}.pdf       # chỉ khi chạy news_pdf --keep-pdf (~44 GB cho 3 năm)
  financials/{TICKER}/{YYYY-MM-DD}.json.gz  # phản hồi gốc, chỉ ghi khi nguồn đổi số liệu
  corporate_actions/{TICKER}/{YYYY-MM-DD}.json.gz  # sự kiện gốc + giá quyền mua, chỉ ghi khi đổi

processed/
  prices/{TICKER}.parquet               # giá đã điều chỉnh (nguồn)
  prices_unadjusted/{TICKER}.parquet    # giá gốc dựng lại, đã kiểm chứng + trần/sàn
  panel/prices.parquet · prices.json     # giá mọi mã gộp một bảng + phiên bản (ml/common/dataset.py)
  indices/{INDEX}.parquet
  foreign_flow/{TICKER}.parquet
  corporate_actions/{TICKER}.parquet
  news/{TICKER}.parquet
  news_pdf/{TICKER}.parquet             # nội dung PDF đính kèm (lớp chữ / OCR), nối qua news_id
  news_events/{TICKER}.parquet
  event_stats.parquet
  financials/{report}/{period}/{TICKER}.parquet  # report: balance_sheet, income_statement, cash_flow, note, ratio
  financials/items/{TICKER}.parquet              # tên chỉ tiêu theo loại doanh nghiệp
  financials/state/{TICKER}.json                 # mã băm lần tải gần nhất, loại doanh nghiệp

features/
  daily/{TICKER}.parquet
  market/daily.parquet                  # độ rộng, trạng thái thị trường
  factors/{YYYY-MM-DD}.parquet          # điểm yếu tố toàn thị trường theo ngày

predictions/
  {model_name}/{YYYY-MM-DD}.parquet     # MỌI dự báo đã phát ra

models/
  {model_name}/{YYYYMMDD}/model.pkl · metrics.json
  {model_name}/latest.json

reports/
  research/{factor}/{YYYYMMDD}.md       # báo cáo nghiên cứu yếu tố
  models/{model_name}/{YYYYMMDD}.md     # báo cáo walk-forward, go/no-go

app.db                                  # SQLite (mục 4.3)
```

Đọc nhiều file một lúc bằng DuckDB, không cần nạp vào cơ sở dữ liệu:

```python
duckdb.sql("SELECT ticker, date, adj_close FROM 'data/processed/prices/*.parquet' WHERE date >= '2020-01-01'").df()
```

**Schema chuẩn:**

| Bảng | Cột |
|---|---|
| `processed/prices` | `ticker, date, open, high, low, close, adj_close, volume, value, return_1d, hit_ceiling, hit_floor` |
| `processed/news` | `news_id, ticker, title, content, source, source_code, category, published_at, updated_at, url, pdf_url, pdf_urls, content_source, received_at, news_type, news_group` (độ tin cậy, loại sự kiện: GĐ 3/8) |
| `processed/news_pdf` | `news_id, ticker, pdf_url, status, error, attempts, pdf_sha256, pdf_bytes, pages_total, pages_read, ocr_pages, content_source, extract_quality, text, engine, processed_at` — bảng riêng vì `news.merge` ghi lại file tin mỗi lần cập nhật |
| `processed/news_events` | `news_id, ticker, event_type, event_magnitude, event_day, car_pre_5, ar_0, car_0_1, car_0_3, car_0_5, car_z_3, abn_volume, overlapping_events, truncated` |
| `predictions/*` | `model_version, horizon, ticker, as_of, target_date, prob_up, prob_flat, prob_down, q10, q50, q90, rank_pct, confidence, abstained, shown_to_user, actual_return` |
| `processed/financials` | mỗi dòng một kỳ: `year, [quarter], period_end, published_date, published_estimated, source_created_at, source_updated_at, <mã chỉ tiêu: isa3, bsa53…>`; tên chỉ tiêu ở `financials/items` (`report, item_id, item, item_en, level, parent`) |

- Mốc thời gian lưu dạng datetime có múi giờ `Asia/Ho_Chi_Minh`.
- Giá lưu theo **đơn vị nghìn đồng**; bot tự định dạng khi hiển thị.
- **Mọi tính toán lợi nhuận/model dùng `adj_close`**.
- **Không xoá mã đã huỷ niêm yết** khỏi dữ liệu lịch sử (chống survivorship bias).
- `received_at` (lúc hệ thống nhận tin) tách biệt với `published_at` (lúc nguồn công bố). Dùng để đo độ trễ, và để backtest chỉ dùng tin **đã thực sự nhận được** tại thời điểm dự báo.
- Ghi file theo kiểu **ghi ra file tạm rồi đổi tên**, để không bao giờ để lại file Parquet hỏng khi tiến trình chết giữa chừng.

### 4.2 Trạng thái trong phiên (bộ nhớ)

| Đối tượng | Nội dung | Ghi chú |
|---|---|---|
| `state.last_price[TICKER]` | giá, % thay đổi, KL lũy kế, trần/sàn/tham chiếu, `src_ts`, `recv_ts` | Bot đọc ở đây |
| `state.board` | ảnh chụp toàn bảng (cho `/thitruong`) | |
| `bus.ticks`, `bus.news`, `bus.alerts` | `asyncio.Queue` có giới hạn kích thước | Hàng đợi tick đầy thì bỏ tick cũ nhất; **không bao giờ bỏ tin hay cảnh báo** |
| `state.health[component]` | heartbeat, độ trễ | |

Những gì phải giữ được khi khởi động lại (chống spam, tin chưa xử lý) nằm trong SQLite, không nằm trong RAM.

### 4.3 SQLite (`data/app.db`)

Mở qua `core/db.py`, bật `journal_mode=WAL`. Migration là các file SQL đánh số trong `core/migrations/`, chạy tự động khi khởi động; không cần alembic.

| Bảng | Nội dung |
|---|---|
| `users` | `telegram_id, created_at, tier (public/premium/admin), settings` |
| `watchlist` | `telegram_id, ticker, rules (json), created_at` |
| `portfolio` | `telegram_id, ticker, quantity, avg_price`, **chỉ khi người dùng tự nhập** |
| `alerts_sent` | lịch sử cảnh báo đã gửi, dùng để chống trùng, chống spam và đo chất lượng cảnh báo |
| `news_inbox` | `news_id, ticker, received_at, status (new/processing/done/failed), attempts`: tin chờ xử lý, không mất tin khi tiến trình chết |
| `bars_1m` | `ticker, ts, open, high, low, close, volume, value`, chỉ cho mã trong universe thanh khoản hoặc đang được theo dõi; giữ 10 phiên, mỗi ngày 15:30 dồn sang `raw/intraday/` |
| `job_runs` | `task, run_date, started_at, finished_at, status, error`: trạng thái task cuối ngày, dùng cho `/trangthai` và chạy bù |

### 4.4 Phạm vi dữ liệu lịch sử — lấy gì, từ bao giờ

Dữ liệu phục vụ **hai mục đích khác nhau**:

| Mục đích | Cần dữ liệu bao xa |
|---|---|
| **Hiển thị và dự báo hôm nay** | Rất gần: tin vài ngày đến vài tuần, giá ~1 năm |
| **Học và kiểm tra model** | Nhiều năm, đi qua nhiều trạng thái thị trường (2018, dịch 2020, tăng 2021, sập 2022, hồi 2023…) để event study đủ mẫu và walk-forward có ý nghĩa |

Tin cũ không ảnh hưởng giá hôm nay, nhưng mỗi tin cũ là **một ví dụ** cho model học. Ngược lại, feature tin tức khi dự báo chỉ nhìn **cửa sổ ngắn**: phần lớn phản ứng giá nằm trong 0–5 phiên sau tin; tin KQKD còn giá trị tới KQKD quý sau.

**Lấy theo thời gian:**

| Dữ liệu | Từ | Lý do |
|---|---|---|
| Giá ngày, chỉ số | **~2016**, càng xa càng tốt | Nhẹ (vài trăm MB toàn thị trường); cần cho momentum 12 tháng và kiểm tra qua nhiều chu kỳ |
| BCTC | **~2015**, theo quý, kèm ngày công bố (nguồn Vietcap IQ hiện chỉ có **từ 2018**) | Tính tăng trưởng cần số liệu các năm trước |
| Tin tức: tiêu đề, ngày, nguồn, loại | **~2018** | Nhẹ; đủ mẫu cho event study |
| Tin tức: PDF + OCR | **3–5 năm gần nhất**, chỉ **loại tin quan trọng** | OCR tốn thời gian; tin cũ hơn phân loại bằng tiêu đề là đủ |
| Nến 1 phút | **Từ khi bắt đầu chạy realtime** | Không cần lịch sử cũ |

**Lọc theo loại tin** (quan trọng hơn lọc theo thời gian):

| Nhóm | Loại tin | Xử lý |
|---|---|---|
| Quan trọng | KQKD, cổ tức, phát hành thêm, giao dịch nội bộ/cổ đông lớn, hợp đồng lớn, M&A, xử phạt, ý kiến kiểm toán | Tải và đọc PDF |
| Trung bình | ĐHCĐ, thay đổi nhân sự cấp cao | Chỉ giữ tiêu đề + link PDF; đọc PDF khi cần |
| Hành chính | Giải trình chênh lệch nhỏ, đính chính, lịch họp, giấy tờ thông thường | Chỉ giữ tiêu đề, không tải PDF |

Phân loại sơ bộ bằng **từ khoá trong tiêu đề** (`config/news_types.yaml`) ngay khi thu thập, để quyết định có tải PDF hay không.

**Lọc theo mã:**
- Làm trước với **VN30**, sau đó mở rộng ra universe thanh khoản (GTGD trung bình 20 phiên > 5 tỷ đồng), cuối cùng toàn thị trường cho giá ngày.
- **Vẫn giữ mã đã huỷ niêm yết** trong dữ liệu lịch sử; thiếu chúng thì kết quả kiểm tra sẽ đẹp giả.

### 4.5 Dữ liệu cũ

Dữ liệu cũ nằm trong bucket `project3` trên máy chủ MinIO của anh mentor (bot chỉ đọc/ghi thư mục con `MINIO_PREFIX`, không động vào `raw/`, `processed/` cũ). Dữ liệu cũ còn nhiều lỗi (mất gần hết tin 2021, giá thiếu nhiều tháng, không rõ đã điều chỉnh hay chưa), nên **chỉ dùng lại tin SSI** (đã khử trùng); giá và BCTC được **tải lại từ nguồn công khai** theo bảng phạm vi ở mục 4.4.

**BCTC (`pipelines/financials.py`, nguồn Vietcap IQ):**
- Từ 2018, theo năm và quý; 4 báo cáo (cân đối, kết quả kinh doanh, lưu chuyển tiền tệ, thuyết minh) + chỉ số tính trên 4 quý gần nhất.
- Bộ chỉ tiêu khác nhau theo loại doanh nghiệp (thường, ngân hàng, chứng khoán, bảo hiểm); mã chỉ tiêu chung: `bsa53` tổng tài sản, `bsa78` vốn chủ, `isa22` LNST cổ đông mẹ. Doanh thu: `isa3` (thường, chứng khoán), `isb38` (ngân hàng), `isi105` (bảo hiểm).
- Số liệu là bản mới nhất của nguồn → chỉ dùng **từ phiên sau `published_date`** (`financials.known_at`). Thiếu ngày công bố thì ước tính theo hạn luật định và đánh dấu `published_estimated`.

**Giá ngày (`pipelines/prices.py`, `pipelines/indices.py`):**
- Nguồn Vietcap trả **giá đã điều chỉnh** theo cổ tức/chia tách; khi có sự kiện quyền thì cả lịch sử cũ thay đổi.
- Hằng ngày chỉ tải 45 ngày gần nhất và lưu bản gốc vào `raw/`. Nếu giá các phiên trùng nhau lệch > 0,2% so với bản đã lưu → tải lại toàn bộ lịch sử mã đó.
- Bỏ nến của phiên chưa chốt (trước 15:00).
- Khi tải toàn bộ: bỏ phần trước khoảng trống > 180 ngày (dữ liệu trước niêm yết hoặc mã cũ bị dùng lại, ví dụ VHM 2011–2017) và các nến khối lượng 0 ở đầu chuỗi.
- `high`/`low` được sửa để bao được `open`/`close` (lỗi lẻ tẻ của nguồn).
- `value` của cổ phiếu = `close × volume` (ước tính; nguồn trống trước 2022 và đơn vị lẫn lộn). `value` của chỉ số được đổi về đồng.
- Ngày nghỉ quá khứ trong `config/holidays.yaml` sinh từ lịch sử VN-Index (`python -m pipelines.indices --holidays`); ngày nghỉ tương lai điền tay.

**Sự kiện quyền (`pipelines/corporate_actions.py`, nguồn Vietcap IQ `events`):**
- Cổ tức tiền (DIV), phát hành cổ phiếu (ISS: cổ tức cổ phiếu, thưởng, quyền mua, ESOP, riêng lẻ...), niêm yết mới (NLIS), chuyển sàn (MOVE), huỷ niêm yết (SUSP); lịch sử từ ~2007. Có cả sự kiện có GDKHQ trong tương lai.
- Giá phát hành quyền mua không có trong danh sách → `events/{id}`: `totalValue / issueVolumn`. Giá đã biết thì dùng lại.
- **Giới hạn tốc độ:** ~100 request liên tục bị chặn IP (HTTP 418 hoặc treo kết nối) hàng chục phút. Pipeline giữ 2 giây/request, gặp 418/429/403 hoặc 3 mã lỗi liên tiếp thì dừng cả lượt. Toàn thị trường ~2,7 giờ.

**Giá gốc (`pipelines/unadjusted.py`):**
- Vietcap điều chỉnh: giá điều chỉnh = giá gốc × tích hệ số f của các sự kiện sau đó; f = giá tham chiếu GDKHQ / giá đóng cửa phiên trước theo công thức của sở, **làm tròn 4 chữ số thập phân**. ESOP, phát hành riêng lẻ không điều chỉnh.
- Dựng ngược từ phiên mới nhất; mỗi đoạn giữa hai ngày GDKHQ được **kiểm chứng bằng bước giá** (giá gốc phải là bội số 10/50/100 đ trên HOSE, 100 đ trên HNX/UPCOM). Không khớp → thử bỏ bớt sự kiện cùng ngày (Vietcap có khi bỏ sót, thường là quyền mua giá 10.000 đ), dò f ±0,3%, rồi f = 1 (Vietcap chưa áp sự kiện mới nhất). Vẫn không khớp → để trống giá gốc, `verified = False`, không đoán.
- Vietcap có khi ghi một sự kiện hai lần (cùng nội dung, cùng tiêu đề) → bỏ bản trùng.
- Sàn từng giai đoạn suy từ sự kiện chuyển sàn (bước giá, biên độ theo sàn lúc đó).
- Trần/sàn: HOSE ±7%, HNX ±10% từ 2014; giá tham chiếu = giá đóng cửa gốc phiên trước (ngày GDKHQ: theo công thức). Không tính cho UPCOM (tham chiếu là giá bình quân phiên trước), phiên sau khi nghỉ > 30 ngày và phiên đầu tiên sau chuyển sàn.
- Kết quả 07/12/2026, VN30: 98,9% phiên kiểm chứng được, 29/30 mã ≥ 99% (STB lệch trước 2016); 0 phiên vượt biên độ. Mẫu ngẫu nhiên (bản thử): UPCOM khớp kém hơn hẳn HOSE/HNX.
- Giá gốc phụ thuộc giá điều chỉnh → **dựng lại sau mỗi lần cập nhật giá** (`--rebuild-only`, không gọi nguồn, vài giây cho VN30).

---

## 5. Lịch chạy

### 5.1 Trong phiên (thành phần `realtime`)

Giờ Việt Nam, ngày giao dịch (đọc từ `core/calendar.py`):

| Khung giờ | Hoạt động |
|---|---|
| 08:30 | Khởi động, nạp giá tham chiếu/trần/sàn vào bộ nhớ, kiểm tra kết nối |
| 09:00–09:15 | ATO — nhận giá, **chưa** chạy cảnh báo khối lượng (dữ liệu đầu phiên nhiễu) |
| 09:15–11:30 | Liên tục — đầy đủ cảnh báo |
| 11:30–13:00 | Nghỉ trưa — giá đứng yên, tin tức vẫn chạy |
| 13:00–14:30 | Liên tục |
| 14:30–14:45 | ATC — cảnh báo giá đóng cửa sau khi khớp ATC |
| 14:45–15:30 | Chốt dữ liệu, so khớp với nguồn EOD |
| Ngoài giờ | Chỉ `news_collector` chạy, polling 5–10 phút |

### 5.2 Cuối ngày (lịch trong `app.main`, `jobs/scheduler.py`)

Thực hiện (12/2026): vòng lặp asyncio tự viết thay APScheduler — phần khó là **chạy bù** khi máy không bật liên tục, và phần đó dựa trên `job_runs`. Mỗi phút: với mỗi task lấy **lần chạy theo lịch gần nhất** đã qua (trong 7 ngày), chạy nếu chưa `done` và task phụ thuộc đã xong; chạy lần lượt, task hằng ngày trước task hằng tuần. Mọi task là tiến trình con `python -m <module>` (`jobs/tasks.py`), log riêng ở `logs/jobs/`. Lỗi → thử lại sau 15 phút, tối đa 3 lần, mỗi lần nhắn admin; xong nhưng log có WARNING → nhắn tóm tắt. Chạy tay: `python -m jobs.run <task>|list|due`. Dưới đây là lịch mục tiêu; task chưa có pipeline thêm dần.

| Giờ | Task | Mô tả |
|---|---|---|
| 15:30 | `update_prices`, `update_indices`, `update_foreign_flow` | Tải dữ liệu EOD, merge vào `processed/` |
| sau `update_prices` | `rebuild_unadjusted` | Dựng lại giá gốc + trần/sàn từ giá mới (không gọi nguồn) |
| 15:30 | `archive_intraday` | Dồn nến 1 phút hôm nay từ SQLite xuống `raw/intraday/`, xoá nến cũ hơn 10 phiên |
| 15:45 | `evaluate_predictions` | Ghi `actual_return` cho các dự báo đến hạn |
| 16:00 | `update_news` | Quét lại tin 3 ngày gần nhất để bù những gì realtime bỏ sót |
| 16:15 | `extract_news_pdf`, `classify_news` | Cho tin chưa được xử lý trong phiên |
| 16:40 | `update_event_study` | AR/CAR cho tin của ~10 phiên gần nhất |
| 16:45 | `build_features`, `update_regime`, `update_factors` | |
| 17:00 | `predict_all_horizons`, `update_ranking` | Dự báo 1 phiên / 1 tuần / 1 tháng; xếp hạng |
| 17:15 | `send_market_summary` | Gửi tóm tắt `/thitruong` cho người đăng ký |
| 20:00 | `refresh_news_features` | Cập nhật dự báo 1 phiên cho mã có tin mới sau 17:00 |
| Thứ 7 02:00 | `update_financials`, `update_corporate_actions` | |
| CN 03:00 | `retrain`, `rebuild_event_stats`, `research_report` | Chỉ đưa model lên `latest` nếu qua cổng đánh giá (mục 9.1) |

**Yêu cầu chung cho mọi task:** rate limit ≥ 0,5 giây/request tới mỗi nguồn, tối đa 4 luồng; retry 3 lần (2s → 4s → 8s); không đánh dấu “xong” khi lỗi giữa chừng — trạng thái ghi vào bảng `job_runs`; task lỗi → báo admin qua Telegram. Khởi động lại sau khi máy tắt thì **chạy bù** các task trong ngày chưa `done`. Task nặng (OCR hàng loạt, `build_features`, `retrain`) chạy trong tiến trình con.

---

## 6. Tin tức có PDF đính kèm & độ tin cậy nguồn tin

Khoảng **80% tin** có file PDF đính kèm. PDF là bằng chứng gốc của tin, nên việc đọc PDF là **phần bắt buộc** của pipeline tin tức — cả cuối ngày lẫn trong phiên.

### 6.1 Trích xuất nội dung PDF

```
PDF (3 trang đầu) — pipelines/cleaning/pdf_extractor.py
 ├─ 1. pypdfium2 đọc lớp chữ ─ ≥ 100 ký tự, có dấu tiếng Việt, không phải font TCVN3/VNI → trang "text"
 └─ 2. còn lại → render 300 DPI → OCR Tesseract `vie` → trang "ocr"
       │   (độ tin cậy < 60 → thử xoay trang, giữ bản tốt hơn: bản scan lộn ngược)
       └─ 3. content_source = "pdf_ocr" nếu có trang OCR, "pdf_text" nếu toàn lớp chữ, "pdf_empty"
             extract_quality (0–1) = trang chữ 1, trang OCR = độ tin cậy/100, giảm nếu < 200 ký tự
             < 0.5 → vẫn lưu, nhưng không dùng làm feature cho model
```

- Xử lý **theo từng trang**: một file có thể có trang chữ và trang scan lẫn lộn.
- Thực tế (mẫu 200 PDF, 12/2026): ~95% PDF tin quan trọng là bản scan hoặc có lớp chữ mất dấu → **OCR là đường chính**. Tesseract `vie`: CER 3,7% (`scripts/ocr_cer.py`), ~3,2 s/trang/luồng; `vie+eng` kém hơn. Chữ viết tay (số công văn, ngày ký) không đọc được.
- Bộ OCR bọc sau interface `OcrEngine` để thay bằng VietOCR / PaddleOCR nếu cần.
- **Trong phiên:** PDF có lớp chữ xử lý ngay (vài giây). PDF scan cần OCR → gửi cảnh báo trước với tier tạm thời dựa trên nguồn, cập nhật nội dung khi OCR xong.
- **Idempotent:** đã có `news_id` + `pdf_sha256` thì bỏ qua.
- Giới hạn: chỉ đọc 3 trang đầu; bỏ qua file > 50 MB (ghi log; mẫu 200 PDF lớn nhất 26 MB); timeout OCR mỗi trang 60 s.
- Bảng số trong PDF BCTC **không** trích xuất — số liệu tài chính lấy từ `pipelines/financials`.

### 6.2 Chấm điểm độ tin cậy

OCR đọc được **nội dung**, nhưng không chứng minh được văn bản là **thật**. Độ tin cậy dựa trên **nguồn gốc** và **tính nhất quán**:

| Tín hiệu | Điểm | Cách kiểm tra |
|---|---|---|
| Tin từ kênh công bố chính thức (sở GDCK, UBCKNN, VSD) | cao | tên nguồn **và** domain của link bài gốc (`url`) khớp `config/trusted_sources.yaml`. Không dùng domain `pdf_url`: PDF tin HOSE/HNX là bản sao trên máy chủ FiinGroup/StoxPlus |
| Có PDF và trích xuất được nội dung | + | `content_source ∈ {pdf_text, pdf_ocr}`, `extract_quality ≥ 0.5` |
| Nội dung PDF khớp tiêu đề (mã CK, tên công ty, từ khoá) | + | so khớp mờ |
| Con số trong tin khớp dữ liệu BCTC | + | đối chiếu `processed/financials` |
| Không có PDF, nguồn ngoài whitelist | thấp | |

| Tier | Ý nghĩa | Hiển thị |
|---|---|---|
| `official` | Đăng trên kênh công bố thông tin chính thức (không cần chờ đọc PDF) | ✅ Chính thức |
| `verified` | Có PDF, nội dung khớp tiêu đề, nguồn ngoài whitelist | 🟢 Có tài liệu |
| `unverified` | Không có PDF hoặc không đọc được | ⚪ Chưa xác minh |

- Thực hiện: `pipelines/credibility.py` — `assess()` cho từng tin (dùng lại trong phiên), `annotate()` cho cả bảng; mỗi tin kèm `tier_reason` và `doc_match` (nội dung PDF có nhắc mã CK / tên công ty không — soát PDF đính nhầm cả với tin ✅). Tier tính lúc đọc, không lưu bảng riêng. Đối chiếu con số với BCTC: chưa làm (GĐ 8).

- Model chỉ dùng tin tier `official` / `verified`. Cảnh báo đẩy cho người dùng mặc định chỉ gửi tin ✅.
- Luật chấm điểm **đơn giản, giải thích được** — không dùng model đen hộp.

---

## 7. Lớp thời gian thực

### 7.1 Mức độ “thời gian thực”

Mục tiêu là **gần thời gian thực: độ trễ 15–60 giây** — đủ cho cảnh báo và tổng quan của nhà đầu tư cá nhân. **Không** xây hệ thống tick-by-tick dưới 1 giây (không cần cho người dùng mục tiêu, phức tạp hơn nhiều). Model dự báo vẫn chạy trên dữ liệu cuối ngày; trong phiên chỉ cập nhật giá, cảnh báo và tin.

### 7.2 Nguồn dữ liệu & adapter

Mọi nguồn được bọc sau interface chung trong `realtime/sources/base.py`, để đổi nguồn không phải sửa phần còn lại:

```python
class PriceSource(ABC):
    async def snapshot(self, tickers: list[str]) -> list[Quote]: ...   # polling
    async def stream(self, tickers: list[str]) -> AsyncIterator[Quote]: ...  # nếu hỗ trợ
```

| Nguồn | Loại | Dùng khi |
|---|---|---|
| Vietcap API công khai (bảng giá/intraday) | Polling 30–60 giây | Giai đoạn A — dễ bắt đầu; API không chính thức, có thể hỏng bất ngờ |
| SSI FastConnect Data | REST + streaming chính thức | Giai đoạn B — cần tài khoản SSI, đăng ký API |
| DNSE market data | Streaming chính thức | Phương án dự phòng |
| Công bố thông tin HOSE/HNX/UBCKNN | Polling 1–2 phút | Nguồn gốc của tin ✅ |
| API tin SSI | Polling 1–2 phút | Bổ sung |

> Trước khi dùng mỗi nguồn: đọc điều khoản sử dụng, đặc biệt là **quyền phân phối lại** dữ liệu cho người khác (mục 10.3).

### 7.3 Luồng xử lý

**Giá:**
```
price_collector ──► chuẩn hoá Quote (ticker, price, change, vol, src_ts, recv_ts)
                ├─► state.last_price[T]        (bot đọc ở đây)
                └─► bus.ticks
                         ├─► bar_aggregator ──► bars_1m (SQLite)
                         └─► alert_engine   ──► bus.alerts ──► bot/notifier ──► Telegram
```

**Tin tức:**
```
news_collector ──► dedup (news_id hoặc hash tiêu đề+mã+thời gian)
               ──► INSERT news_inbox (status=new) ──► bus.news
news_worker    ──► tải PDF ─► trích xuất ─► credibility ─► news_classify
               ──► ghi processed/news (gom mỗi 5 phút) ─► news_inbox.status = done
               ──► nếu tier ✅ và có người theo dõi mã ─► bus.alerts
```

- **Không mất tin khi tiến trình chết:** tin được ghi vào `news_inbox` *trước* khi xử lý. Khi khởi động lại, `news_worker` xử lý tiếp mọi tin chưa `done`. Giá thì không cần: khởi động lại lấy snapshot mới.
- OCR chậm nên chạy trong tiến trình con, không chặn vòng lặp asyncio.
- Mọi bộ xử lý phải **idempotent**: cùng một tick hoặc tin xử lý hai lần không tạo hai cảnh báo (kiểm tra `alerts_sent`).

### 7.4 Cảnh báo (`alert_engine`)

| Loại | Điều kiện mặc định | Ghi chú |
|---|---|---|
| Biến động giá | \|% thay đổi\| > max(3%, 2 × độ biến động ngày của mã) | Người dùng chỉnh được ngưỡng |
| Trần / sàn | Chạm hoặc cách < 1% | |
| Khối lượng bất thường | KL lũy kế > 3 × TB **cùng khung giờ** 20 phiên | So cùng khung giờ vì đầu/cuối phiên luôn đông hơn |
| Tin chính thức mới | Tin ✅ của mã đang theo dõi | Kèm tóm tắt 2 dòng + tác động lịch sử của loại tin (mục 9.7) |
| Thị trường | VN-Index ±2%, độ rộng thị trường cực đoan | Cho người đăng ký `/thitruong` |

**Chống spam:** mỗi (người dùng, mã, loại) tối đa 1 lần / 30 phút; gộp nhiều cảnh báo cùng lúc thành một tin nhắn; giới hạn tổng ~20 cảnh báo/người/ngày.

**Giới hạn Telegram:** ~1 tin/giây cho mỗi chat, ~30 tin/giây toàn bot → `bot/notifier.py` gửi qua hàng đợi có điều tiết tốc độ; khi đông người dùng, cảnh báo cùng nội dung gửi lần lượt.

### 7.5 Độ ổn định

- **Mất kết nối:** tự kết nối lại, backoff tăng dần (1s → 2s → … → 60s). Heartbeat: 60 giây không có dữ liệu trong giờ giao dịch = mất kết nối.
- **Lấp khoảng trống:** sau khi kết nối lại, gọi REST/snapshot để lấy trạng thái hiện tại và nến bị thiếu.
- **Đo độ trễ:** `recv_ts − src_ts` cho mỗi nguồn. Trễ > 2 phút → báo admin, và bot hiển thị *“⏱ dữ liệu trễ X phút”* thay vì trả giá cũ như giá mới.
- **Đối soát cuối ngày:** 15:30 so giá đóng cửa từ realtime với nguồn EOD; lệch → ghi log, ưu tiên nguồn EOD.
- **Chuyển nguồn dự phòng:** nguồn chính lỗi > 5 phút → tự chuyển sang nguồn polling dự phòng.

---

## 8. Bot Telegram & trải nghiệm người dùng

### 8.1 Danh sách lệnh

| Lệnh | Mô tả | Dữ liệu |
|---|---|---|
| `/start`, `/help` | Giới thiệu, hướng dẫn cho người mới | — |
| **`/tongquan FPT`** | **Lệnh chủ lực** — thẻ tổng quan (8.2) | tất cả |
| `/thitruong` | Trạng thái thị trường, độ rộng, ngành mạnh/yếu, khối ngoại | state + features/market |
| `/gia FPT` | Giá (trong phiên nếu có), biểu đồ nến | state + processed/prices |
| `/tin FPT` | Tin mới nhất kèm ✅🟢⚪ và link PDF | processed/news |
| `/bctc FPT` | Chỉ số tài chính chính | processed/financials |
| `/kythuat FPT` | Chỉ báo kỹ thuật, diễn giải dễ hiểu | features |
| `/dubao FPT` | Dự báo chi tiết 3 khung thời gian (alias: `/ngaymai` → chỉ khung 1 phiên) | predictions |
| `/xephang [ngành]` | Top mã theo điểm tổng hợp (khung 1 tháng) | ranking |
| `/kiemtra FPT` | Kiểm tra rủi ro trước khi quan tâm tới một mã (8.4) | features/risk |
| `/danhmuc` | Nhập danh mục → phân tích rủi ro tập trung, mức lỗ có thể xảy ra | SQLite + risk |
| `/tacdong FPT` | Tác động của các tin gần đây | news_events |
| `/tuongtu FPT` | Mã có “DNA” tương tự | similarity |
| `/theodoi FPT`, `/botheodoi FPT` | Bật/tắt cảnh báo cho mã | SQLite |
| `/hieuqua` | **Công khai** độ chính xác thực tế của các dự báo | predictions |
| `/giaithich <thuật ngữ>` | Giải thích thuật ngữ (P/E, RSI, T+2…) | glossary |
| Hỏi tự do | Trả lời bằng LLM, **chỉ dựa trên dữ liệu trong hệ thống**, kèm nguồn | tất cả |

### 8.2 Thẻ `/tongquan`

```
📊 FPT — Tổng quan 07/12/2026 10:42        Giá: 96,5 (+1,2%)  ⏱ trễ 15 phút

🚦 Tóm tắt: XU HƯỚNG TÍCH CỰC · RỦI RO TRUNG BÌNH

📈 Xu hướng      Tăng 3 tháng, đang trên MA50 · mạnh hơn 78% số mã
🌐 Thị trường    VN-Index: đi ngang · ngành Công nghệ: mạnh
🔮 Dự báo
   1 tháng: nhóm 15% điểm cao nhất          (tin cậy: khá)
   1 tuần:  58% tăng · khoảng 93 → 101      (tin cậy: trung bình)
   1 phiên: không có tín hiệu rõ
💰 Định giá      P/E 19 · cao hơn TB ngành (15) · LN tăng 22%
📰 Tin gần đây   ✅ KQKD Q3: LNST +22% → giá +2,4% sau 3 phiên
⚠️ Rủi ro        Dao động TB ±1,8%/ngày · tháng xấu nhất 1 năm qua −14%
                 → 10 triệu đồng, trong 1 tháng xấu có thể còn ~8,6 triệu

🎓 Người mới nên biết: P/E cao nghĩa là thị trường kỳ vọng nhiều; nếu KQKD
   quý tới kém kỳ vọng, giá có thể giảm mạnh.

📏 Độ chính xác thực tế (90 ngày): dự báo 1 tuần đúng hướng 56% (n = 4.120)
ℹ️ Thông tin thống kê, không phải khuyến nghị mua/bán.
[📖 Giải thích thuật ngữ] [📈 Biểu đồ] [📰 Tin tức] [🔔 Theo dõi]
```

**Quy tắc cho “đèn giao thông”:**
- **Xu hướng** (TÍCH CỰC / TRUNG TÍNH / TIÊU CỰC): từ vị trí giá so với MA50/MA200, momentum, xếp hạng tương đối — luật cố định, giải thích được.
- **Rủi ro** (THẤP / TRUNG BÌNH / CAO): từ độ biến động, drawdown, thanh khoản, trạng thái cảnh báo/kiểm soát.
- Đèn **không** phải tín hiệu mua/bán; đèn tóm tắt trạng thái hiện tại.

### 8.3 Nguyên tắc trình bày cho người mới

- **Một dòng tóm tắt đầu tiên** — người mới có thể chỉ đọc dòng này.
- **Quy rủi ro ra tiền** (“10 triệu còn ~8,6 triệu”) thay vì % hay độ lệch chuẩn.
- **Khoảng thay vì một con số** (“93 → 101”), luôn kèm độ tin cậy.
- **Dám nói “không có tín hiệu rõ”** khi model không chắc.
- **Mỗi thuật ngữ đều có nút giải thích**; mục “Người mới nên biết” sinh từ luật (P/E cao, mã đầu cơ, thanh khoản thấp, sắp GDKHQ…).
- Thời điểm dữ liệu luôn hiển thị (giờ cập nhật, độ trễ).

### 8.4 `/kiemtra` và `/danhmuc`

`/kiemtra FPT` — danh sách kiểm tra dạng ✅/⚠️/❌:
- Thanh khoản: GTGD TB 20 phiên (< 5 tỷ → ⚠️ khó bán khi cần).
- Trạng thái: cảnh báo / kiểm soát / hạn chế giao dịch → ❌.
- Biến động: dao động ngày, mức sụt giảm lớn nhất 1 năm, quy ra tiền.
- Tin tức: tin gần đây có ✅ hay chỉ ⚪.
- Định giá so với ngành; sắp có sự kiện (GDKHQ, KQKD, ĐHCĐ).
- Thống kê (GĐ 7, `bot/services/signals.py`): mã thuộc nhóm 20% xấu nhất trong nhóm mã ≥ 5 tỷ/phiên theo các chỉ số đã kiểm chứng (dao động mạnh, xa đỉnh 52 tuần, E/P thấp/lỗ, GTGD tăng vọt, phiên tăng đột biến) — kèm lợi suất lịch sử của nhóm; 1–2 dấu hiệu ⚠️, ≥ 3 ❌. Mã ngoài nhóm nghiên cứu: không đánh giá. Dấu hiệu mạnh nhất cũng là một câu “Người mới nên biết” trong `/tongquan`.
- Gợi ý cỡ vị thế mang tính giáo dục: *“Nếu bạn chỉ chấp nhận mất tối đa 2% tổng vốn và đặt điểm cắt lỗ −7%, khoản đầu tư vào mã này nên ≤ ~28% vốn.”* — công thức hiển thị rõ, người dùng tự nhập con số.

`/danhmuc` — người dùng **tự nhập** mã + khối lượng (không kết nối tài khoản chứng khoán):
- Tỉ trọng theo mã và ngành; cảnh báo > 30% vào một mã hoặc > 50% vào một ngành.
- Mức lỗ có thể xảy ra trong 1 tháng xấu (VaR lịch sử 95%) quy ra tiền.
- Tương quan giữa các mã (đa dạng hoá thật hay giả).

### 8.5 Thiết kế kỹ thuật

- **Long polling** cả khi phát triển lẫn khi chạy thật: không cần tên miền, HTTPS hay mở cổng.
- **Cache** dữ liệu Parquet trong RAM (TTL 10 phút); giá trong phiên đọc trực tiếp `realtime/state`.
- **Validate input:** mã phải có trong danh mục; gợi ý mã gần đúng (rapidfuzz).
- **Giới hạn tần suất:** ~10 lệnh/phút/người.
- **Lỗi:** không trả stack trace; log kèm `user_id`, lệnh, mã.
- **Phân quyền dữ liệu giá:** người dùng `public` thấy giá trễ `PRICE_DELAY_MINUTES` (mặc định 15); `admin`/`premium` (khi có thoả thuận dữ liệu hợp lệ) thấy giá gần thời gian thực (mục 10.3).
- `bot/wording.py` kiểm tra mọi tin nhắn dự báo: có dòng miễn trừ, không chứa từ cấm (mục 10.1). Có test tự động.

**Vì sao Telegram:** miễn phí, phổ biến với nhà đầu tư Việt, hỗ trợ ảnh/nút bấm tốt. Nếu cần Discord, viết thêm `bot_discord/` dùng chung `services/`.

---

## 9. Mô hình & thuật toán

| Bài toán | Câu hỏi | Lệnh | Mục |
|---|---|---|---|
| Nghiên cứu yếu tố | Yếu tố nào thực sự có tác dụng trên thị trường Việt Nam? | (nội bộ) | 9.2 |
| Trạng thái thị trường | Thị trường đang tăng / giảm / đi ngang / biến động mạnh? | `/thitruong` | 9.3 |
| Dự báo đa khung | Xác suất & khoảng giá sau 1 phiên / 1 tuần / 1 tháng | `/dubao`, `/tongquan` | 9.4 |
| Xếp hạng | Mã nào đang có điểm tổng hợp cao nhất? | `/xephang` | 9.5 |
| Rủi ro | Mã/danh mục này có thể lỗ bao nhiêu? | `/kiemtra`, `/danhmuc` | 9.6 |
| Tác động tin tức | Tin này ảnh hưởng giá thế nào? | `/tacdong` | 9.7 |
| Mã tương tự | Mã nào giống mã này? | `/tuongtu` | 9.8 |

**Thứ tự xây dựng:** khung đánh giá (9.1) → nghiên cứu yếu tố (9.2) → trạng thái thị trường (9.3) → xếp hạng & dự báo 1 tháng → 1 tuần → 1 phiên. Khung càng dài, lợi thế càng thật và càng ít bị phí giao dịch ăn mất; khung 1 phiên khó nhất nên làm sau cùng.

### 9.1 Khung đánh giá chung (bắt buộc cho mọi model)

**Chống rò rỉ tương lai:**
- Feature tại thời điểm dự báo chỉ dùng dữ liệu **đã thực sự có** lúc đó: tin sau 14:45 tính cho phiên sau; tin dùng `received_at`, không dùng `published_at` nếu nhận trễ.
- BCTC chỉ dùng **sau ngày công bố**.
- Scaler, chọn feature, tune tham số chỉ fit trên phần train của từng fold.

**Chia dữ liệu:**
- **Walk-forward mở rộng:** train đến tháng M → test tháng M+1 → trượt. Không xáo trộn ngẫu nhiên.
- **Purging + embargo:** bỏ mẫu train có nhãn chồng lấn thời gian với tập test (nhãn 1 tháng → bỏ ~21 phiên giáp ranh).
- **Holdout cuối:** 6 tháng gần nhất **khoá lại**, chạy 1 lần cho mỗi phiên bản lớn.
- **Nhật ký nghiên cứu:** mọi cấu hình đã thử được ghi vào `reports/` — số lần thử dùng để đánh giá mức độ “may mắn” của kết quả tốt nhất.

**Baseline bắt buộc:** đoán lớp phổ biến nhất · quán tính · đảo chiều · logistic regression 5 feature · (với xếp hạng) momentum 12-1 đơn thuần.

**Chỉ số:**
- Dự báo xác suất: log loss, Brier, ROC-AUC, độ chính xác nhóm tự tin cao. AUC tính **theo từng fold rồi lấy trung bình**, không gộp mọi fold: tỉ lệ tăng nền đổi theo giai đoạn làm AUC gộp lệch (feature ngẫu nhiên cho ~0,48).
- Xếp hạng: **IC** theo ngày/tháng, chênh lệch lợi nhuận nhóm cao nhất − thấp nhất.
- Khoảng giá: tỉ lệ giá thực rơi vào khoảng 80% (mục tiêu 75–85%).
- **Danh mục mô phỏng sau phí** (môi giới ~0,15–0,25%/chiều + thuế bán 0,1% + trượt giá), ràng buộc **T+2**, chỉ mã đủ thanh khoản: Sharpe, max drawdown, vòng quay vốn, kết quả theo **từng giai đoạn thị trường** (2018, 2020, 2022, 2023…).

**Cổng phát hành (go/no-go):** model chỉ lên `latest` và hiển thị khi:
1. Vượt **mọi** baseline trên walk-forward, ổn định ≥ 70% số tháng test.
2. Không kém phiên bản đang chạy trên holdout.
3. Xác suất đã hiệu chỉnh: nhóm dự báo 60% thực tế đúng 55–65%.
4. Không có giai đoạn thị trường nào mà model thua baseline nặng.

> **Kỳ vọng thực tế:** khung 1 phiên AUC 0,53–0,57; khung 1 tháng IC 0,03–0,08. **Số cao hơn nhiều gần như chắc chắn là rò rỉ dữ liệu.**

### 9.2 Nghiên cứu yếu tố (`ml/research/`)

Trước khi đưa bất kỳ yếu tố nào vào ML, kiểm chứng riêng từng yếu tố trên dữ liệu Việt Nam:

1. Viết **giả thuyết trước** (ví dụ: *“Momentum 12 tháng bỏ tháng gần nhất dự báo lợi nhuận tháng sau trên HOSE”*).
2. Mỗi tháng chia các mã đủ thanh khoản thành 5–10 nhóm theo yếu tố.
3. Đo lợi nhuận tháng sau của từng nhóm, chênh lệch nhóm cao − thấp, IC, theo từng năm.
4. Báo cáo vào `reports/research/{factor}/`.

**Danh sách yếu tố khởi điểm:**

| Nhóm | Yếu tố |
|---|---|
| Đà giá | Momentum 12-1, 6-1, 3 tháng; đảo chiều ngắn hạn 1 tuần / 1 tháng |
| Chất lượng | ROE, biên lợi nhuận gộp, nợ/vốn chủ, ổn định lợi nhuận |
| Định giá | E/P, B/P, EV/EBITDA (so trong ngành) |
| Rủi ro | Biến động thấp, beta thấp |
| Thanh khoản | GTGD, thay đổi thanh khoản |
| Sự kiện | Mức bất ngờ KQKD (giá trôi tiếp sau KQKD), mua/bán nội bộ |
| Dòng tiền | Mua/bán ròng khối ngoại, tự doanh (nếu có dữ liệu) |

Chỉ yếu tố có chênh lệch ổn định qua nhiều năm và hợp lý về kinh tế mới được dùng ở 9.4 và 9.5.

### 9.3 Trạng thái thị trường (`ml/regime.py`)

- Phân loại hằng ngày: **tăng / giảm / đi ngang / biến động mạnh**, dựa trên xu hướng VN-Index (MA50/MA200), độ biến động 20 phiên, độ rộng thị trường (% mã trên MA50).
- Bản đầu: **luật cố định**, giải thích được. Nâng cấp: Hidden Markov Model, chỉ giữ nếu giúp dự báo tốt hơn.
- Dùng cho: `/thitruong`, dòng “Thị trường” trong `/tongquan`, và làm **feature** cho model dự báo (cùng một tín hiệu có ý nghĩa khác nhau trong thị trường tăng và giảm).

### 9.4 Dự báo đa khung thời gian (`ml/forecast/`)

| Khung | Nhãn | Thuật toán chính | Hiển thị |
|---|---|---|---|
| **1 tháng** (~21 phiên) | Thứ hạng lợi nhuận so với các mã khác + quantile | LightGBM LambdaRank + quantile | Nhóm phần trăm (“top 15%”), khoảng giá |
| **1 tuần** (5 phiên) | 3 lớp tăng / đi ngang / giảm (ngưỡng theo độ biến động của mã) + quantile 10/50/90 | LightGBM đa lớp + quantile | Xác suất tăng, khoảng giá 80% |
| **1 phiên** | 3 lớp như trên + quantile | LightGBM | Xác suất, biên độ dự kiến; thường là “không có tín hiệu rõ” |

**Universe:** mã có GTGD TB 20 phiên > 5 tỷ đồng, không bị cảnh báo/kiểm soát. Ngoài universe → bot trả lời “không đủ thanh khoản để dự báo”.

**Features (dùng chung, mỗi khung chọn lọc riêng):**
- *Yếu tố đã kiểm chứng* từ 9.2.
- *Giá & khối lượng:* lợi nhuận 1/3/5/10/20 phiên, vị trí giá đóng trong biên độ ngày, ATR, volume / TB 20 phiên, chuỗi phiên tăng/giảm.
- *Đặc thù Việt Nam:* chạm trần/sàn, số phiên trần/sàn liên tiếp, biên độ theo sàn (±7/10/15%), hàng về tài khoản T+2, đáo hạn phái sinh VN30F, khối ngoại.
- *Thị trường:* trạng thái thị trường (9.3), VN-Index/ngành 1 & 5 phiên, độ rộng.
- *Tin tức:* có tin ✅/🟢, loại sự kiện, tác động lịch sử của loại tin (9.7).
- *Cơ bản* (chủ yếu cho khung 1 tháng): P/E, P/B, ROE, tăng trưởng — chỉ sau ngày công bố.
- *Lịch:* thứ trong tuần, sắp GDKHQ, mùa KQKD.

**Thuật toán (thứ tự thử):** baseline → logistic/ridge → **LightGBM** (chính) → ensemble 2–3 model nếu cải thiện ổn định → mô hình chuỗi (LSTM/Transformer) chỉ thử sau cùng, chỉ giữ nếu thắng LightGBM.

**Sau khi dự báo:**
- **Hiệu chỉnh xác suất** (isotonic) trên dữ liệu ngoài mẫu.
- **Hiệu chỉnh khoảng** (conformal) để khoảng 80% thực sự chứa ~80% kết quả.
- **Quyền từ chối:** xác suất lớp cao nhất < ngưỡng → “không có tín hiệu rõ”.
- **Độ tin cậy** hiển thị (thấp / trung bình / khá) = độ chính xác thực tế của nhóm dự báo tương tự.
- **SHAP:** 3 yếu tố đóng góp lớn nhất, diễn giải bằng câu chữ (“VN-Index tăng 3 phiên”, “KL gấp 1,8 lần TB”).

**Hiển thị `/dubao FPT`:**
```
🔮 FPT — dự báo sau phiên 07/12/2026

1 tháng  Nhóm 15% điểm cao nhất thị trường · khoảng 88 → 108   (tin cậy: khá)
1 tuần   Tăng 58% · Đi ngang 24% · Giảm 18% · khoảng 93 → 101  (tin cậy: trung bình)
1 phiên  Không có tín hiệu rõ

Yếu tố chính: đà tăng 6 tháng mạnh · KQKD Q3 vượt kỳ vọng ✅ · thị trường đi ngang
Độ chính xác thực tế 90 ngày: 1 tháng 61% · 1 tuần 56% · 1 phiên 52%  → /hieuqua
ℹ️ Thông tin thống kê, không phải khuyến nghị mua/bán. Mua hôm nay chiều T+2 mới bán được.
```

### 9.5 Xếp hạng (`ml/ranking.py`, `/xephang`)

- Điểm tổng hợp = dự báo khung 1 tháng (9.4); bản đầu trước khi có model: trung bình chuẩn hoá các yếu tố đã kiểm chứng (9.2).
- Cập nhật hằng ngày, **thiết kế cho thời gian giữ 1–4 tuần** (ít giao dịch → ít phí).
- Lọc theo ngành, sàn, vốn hoá. Luôn kèm rủi ro của từng mã.
- Đo hiệu quả bằng danh mục mô phỏng “top 10, cân bằng tỉ trọng, cân lại mỗi tuần, sau phí” — công khai trong `/hieuqua`.
- **Bản 0 (08/12/2026):** trung bình đều thứ hạng % của `low_vol` và `dist_52w_high` trong nhóm ≥ 5 tỷ/phiên, tính trong `build_market` (`score_v0`). Kiểm chứng trước holdout: giữ 1 tháng +15,7%/năm sau phí, cân lại mỗi tuần chỉ +7,3%/năm do phí — với các yếu tố chậm như hiện tại, kỳ giữ 1 tháng hợp hơn; model GĐ 9 phải so với cả hai mốc này.

### 9.6 Rủi ro (`features/risk.py`)

- Độ biến động ngày (20/60 phiên), ATR.
- Max drawdown 1 năm, **tháng xấu nhất** 1 năm.
- VaR lịch sử 95% 1 tháng → quy ra tiền theo số tiền người dùng nhập (mặc định 10 triệu).
- Beta với VN-Index, tương quan giữa các mã (cho `/danhmuc`).
- Thanh khoản: số ngày cần để bán một lượng tiền X mà không vượt 10% KL TB.

Phần này **không cần ML**, chính xác và có giá trị nhất cho người mới — làm sớm (trước các model dự báo).

### 9.7 Tác động của tin tức (`ml/event/`, `/tacdong`)

**Bước 1 — Đo tác động thực tế (event study):**
```
β           = hồi quy lợi nhuận mã theo VN-Index trên 120 phiên trước tin (bỏ 10 phiên sát tin)
AR(t)       = r_mã(t) − β · r_VNINDEX(t)
CAR[a,b]    = Σ AR(t), t từ a đến b       (đo [-5,-1], [0,0], [0,+1], [0,+3], [0,+5])
CAR_z       = CAR / (σ_AR × √số phiên)
abn_volume  = KL ngày 0 / TB KL 20 phiên trước
```
- **Ngày 0** = phiên đầu tiên sau khi tin công bố (sau 14:45 hoặc cuối tuần → phiên kế tiếp).
- `CAR[-5,-1]` lớn → dấu hiệu **rò rỉ thông tin**.
- Chạm trần/sàn nhiều phiên → `truncated`. Nhiều tin cùng ngày → `overlapping_events`.
- **Có nến 1 phút** (lớp thời gian thực) → đo thêm phản ứng trong 30/60 phút sau tin công bố trong phiên.
- Nâng cấp: mô hình đa nhân tố (thị trường + ngành + quy mô).

**Bước 2 — Phân loại sự kiện & trích con số** (`pipelines/news_classify.py`):

| `event_type` | `event_magnitude` |
|---|---|
| `earnings` (KQKD) | % tăng trưởng LNST so với cùng kỳ, % hoàn thành kế hoạch |
| `dividend_cash` / `dividend_stock` | tỉ lệ, ngày ĐKCC |
| `issuance` | tỉ lệ pha loãng, giá phát hành / thị giá |
| `insider_trade` | chiều mua/bán, khối lượng / KL lưu hành |
| `contract`, `mna` | giá trị / doanh thu năm |
| `penalty`, `audit_qualified`, `legal` | mức độ |
| `agm`, `personnel`, `admin` | — |

Bản đầu: luật từ khoá trên tiêu đề + nội dung PDF. Sau đó: LLM phân loại & trích số, đánh giá trên ~300 tin gán nhãn tay (≥ 90% đúng loại).

**Bước 3 — Thống kê lịch sử theo loại** (`ml/event/stats.py` → `event_stats`): `n`, CAR trung bình/trung vị, % dương, khoảng tin cậy 95% (bootstrap theo cụm ngày 0), theo loại × độ lớn × thanh khoản (GTGD TB 20 phiên: 1–5 tỷ / ≥ 5 tỷ; thay cho vốn hoá). `n < 30` → “chưa đủ dữ liệu”, lùi về thống kê cả loại. Mức nền: tin hành chính cũng có CAR TB ≈ −0,3% [0,+3] (mã vừa/nhỏ kém VN-Index) — hiển thị so với mức nền.

**Bước 4 — Model tác động tin mới:** nhãn `CAR_z[0,+3]` 3 nhóm; chỉ dùng nếu thắng baseline “trung bình lịch sử của loại tin”.

**Hiển thị mẫu:**
```
✅ FPT — Công bố KQKD Q3/2026  (PDF chính thức)
   LNST +22% so với cùng kỳ · hoàn thành 78% kế hoạch năm
📊 Tác động thực tế: +2,4% sau 3 phiên (sau khi trừ thị trường), KL gấp 2,1 lần TB
📚 Lịch sử tin "KQKD tăng trưởng >20%": TB +1,5%, 64% tăng (n = 860)
ℹ️ Thông tin thống kê, không phải khuyến nghị mua/bán.
```

### 9.8 Mã tương tự (`/tuongtu`)

Chuyển notebook `company_dna_clustering` (scaler → PCA → KMeans) thành code; bổ sung tương quan lợi nhuận 1 năm; trả về 5 mã gần nhất theo khoảng cách. Huấn luyện lại mỗi quý.

### 9.9 Theo dõi hiệu quả thực tế

- **Ghi lại mọi dự báo** vào `predictions/`, kể cả dự báo không hiển thị hoặc bị từ chối.
- `evaluate_predictions` chạy mỗi ngày.
- **`/hieuqua` công khai cho mọi người dùng:** độ chính xác theo khung, theo độ tin cậy, theo trạng thái thị trường; danh mục mô phỏng top 10 so với VN-Index — **kể cả khi kết quả xấu**. Đây là nguồn tạo niềm tin chính.
- **Cầu dao tự ngắt:** IC/AUC 60 phiên gần nhất ≤ mức ngẫu nhiên hoặc thấp hơn hẳn backtest → tự ẩn khung dự báo đó khỏi `/tongquan`, `/dubao` và báo admin.

### 9.10 Mức độ “tối ưu” & lộ trình cải tiến

Thiết kế **cố ý bắt đầu đơn giản**; trên thị trường tài chính **không có thuật toán tối ưu cố định**. Mục tiêu là vòng lặp *đo → cải tiến → đo lại* có kỷ luật. Mọi nâng cấp phải qua cổng 9.1.

| Phần | Phiên bản đầu | Nâng cấp khi đã có số đo |
|---|---|---|
| Dữ liệu | OHLCV điều chỉnh, tin, BCTC | Khối ngoại, tự doanh, nến 1 phút, sổ lệnh |
| Nhãn | Ngưỡng theo độ biến động | Triple-barrier (chốt lời / cắt lỗ / hết thời gian) |
| Kiểm định | Walk-forward + purging + holdout | Combinatorial purged CV; Deflated Sharpe cho nhiều lần thử |
| Model | LightGBM | Optuna trong walk-forward; ensemble; model theo trạng thái thị trường |
| Feature | Thủ công + yếu tố đã kiểm chứng | Chọn lọc bằng SHAP + độ ổn định theo thời gian |
| Tin tức | Luật từ khoá | LLM trích xuất; PhoBERT fine-tune cho tin tài chính tiếng Việt |
| Trạng thái thị trường | Luật cố định | Hidden Markov Model |
| Event study | β VN-Index | Đa nhân tố; phản ứng trong phiên |

---

## 10. Diễn đạt, pháp lý & dữ liệu

> Phần này là định hướng kỹ thuật, **không phải tư vấn pháp lý**. Trước khi mở bot cho công chúng hoặc thu phí, cần hỏi luật sư.

### 10.1 Diễn đạt

- Tư vấn đầu tư chứng khoán là hoạt động cần giấy phép theo Luật Chứng khoán. Bot **cung cấp thông tin thống kê**, không đưa ra khuyến nghị.
- **Từ cấm** trong tin nhắn bot (kiểm tra tự động bởi `bot/wording.py`): “nên mua”, “nên bán”, “mua vào”, “bán ra”, “điểm mua”, “chắc chắn tăng”, “cam kết”, “khuyến nghị”…
- Dùng: “xác suất”, “lịch sử cho thấy”, “thống kê”, “khoảng có khả năng”.
- Không cá nhân hoá kiểu “bạn nên đầu tư X triệu vào Y”. Gợi ý cỡ vị thế chỉ hiển thị **công thức** và con số người dùng tự nhập.
- Mọi tin nhắn có dự báo kèm dòng miễn trừ.

### 10.2 Dữ liệu người dùng

- Chỉ lưu `telegram_id`, cài đặt, danh sách theo dõi, danh mục **do người dùng tự nhập**.
- Không yêu cầu, không lưu thông tin đăng nhập tài khoản chứng khoán.
- Lệnh `/xoadulieu` xoá toàn bộ dữ liệu của người dùng.

### 10.3 Quyền dữ liệu giá

- Dữ liệu giá thời gian thực thuộc quyền của Sở giao dịch; **phân phối lại cho công chúng thường cần giấy phép**.
- Mặc định: người dùng `public` thấy giá **trễ 15 phút** (`PRICE_DELAY_MINUTES`); chỉ bật gần thời gian thực khi có thoả thuận hợp lệ (ví dụ hợp tác với công ty chứng khoán hoặc đơn vị phân phối dữ liệu).
- Cảnh báo tin công bố thông tin (thông tin công khai) không bị giới hạn này, nhưng phải dẫn link nguồn gốc; không chép nguyên văn bài báo.

---

## 11. Cấu hình & bảo mật

- `core/config.py` dùng `pydantic-settings`: khai báo kiểu, **báo lỗi ngay khi thiếu biến bắt buộc**.
- Không có giá trị mặc định cho secret.
- `.env.example` liệt kê đủ biến, để trống giá trị; `.env`, `data/`, `logs/` nằm trong `.gitignore`.
- Không log secret, kể cả một phần.
- **Không mở cổng nào ra internet:** bot dùng long polling (Telegram không cần gọi vào máy); SQLite và Parquet chỉ là file trên máy.
- **MinIO:** máy chủ của anh mentor, dùng khi anh đồng ý. Thông tin đăng nhập chỉ nằm trong `.env` (đã xoá khỏi code và lịch sử git). Luôn đặt `MINIO_PREFIX` để bot chỉ thấy thư mục con của mình. Nên xin anh đổi mật khẩu root và cấp access key riêng cho bucket.
- **Sao lưu hằng đêm:** `data/app.db` (dùng API backup của sqlite3, không copy file đang mở), `processed/`, `models/`, `predictions/` sang ổ khác hoặc MinIO. `raw/` tải lại được nên ưu tiên thấp hơn.

---

## 12. Phụ thuộc, hạ tầng & chi phí

- **Không dùng `vnstock`/`vnstock3`/`vnai`:** PyPI đã cách ly các gói này từ 24/09/2026 để rà soát bảo mật, và `vnai` thu thập thông tin máy rồi gửi về máy chủ của họ. Thay bằng `sources/vci.py` gọi thẳng API công khai của Vietcap qua `httpx`.
- Thư viện chính: `python-telegram-bot`, `apscheduler`, `pydantic-settings`, `pandas`, `pyarrow`, `duckdb`, `pandas-ta`, `scikit-learn`, `lightgbm`, `optuna`, `shap`, `mplfinance`, `rapidfuzz`, `pypdfium2`, `pytesseract`, `httpx`, `websockets`. `minio` chỉ cần khi dùng backend MinIO. SQLite có sẵn trong Python.
- Phần mềm hệ thống: **Tesseract OCR** (`vie`, tessdata_best). Không cần Poppler: `pypdfium2` vừa đọc lớp chữ vừa render trang. Trên Windows đặt `TESSERACT_CMD` nếu `tesseract` không có trong PATH.
- **Không bắt buộc Docker.** `docker-compose.yml` chỉ giữ MinIO, là tuỳ chọn, dùng để sao lưu hoặc đọc dữ liệu cũ.
- Tách `requirements.txt` và `requirements-dev.txt`. Không cài torch/transformers cho tới khi thực sự cần. Ghim phiên bản mọi thư viện.

**Chi phí, mục tiêu 0 đồng:**

| Thành phần | Chi phí | Ghi chú |
|---|---|---|
| Telegram Bot API | Miễn phí | |
| API công khai Vietcap, API tin SSI, công bố thông tin sở GDCK | Miễn phí | API không chính thức nên có thể hỏng hoặc bị giới hạn tần suất |
| SSI FastConnect Data / DNSE (GĐ 10) | Thường miễn phí với tài khoản chứng khoán, cần đăng ký | Đọc điều khoản: thường chỉ cho dùng cá nhân |
| Python, thư viện, SQLite, DuckDB, Tesseract | Miễn phí, mã nguồn mở | |
| Máy chạy | 0 đồng nếu chạy trên máy cá nhân | **Tuỳ chọn trả phí:** VPS nhỏ nếu cần chạy 24/7 |
| Hỏi đáp LLM (GĐ 11) | **Tuỳ chọn trả phí** | Có thể bỏ qua, hoặc dùng model chạy local |
| Tên miền, HTTPS | Không cần | Long polling không cần |

---

## 13. Kiểm thử

- `tests/pipelines/` — hàm làm sạch với DataFrame mẫu (không gọi mạng).
- `tests/realtime/` — adapter giả phát tick/tin theo kịch bản: mất kết nối, dữ liệu trùng, dữ liệu trễ; kiểm tra không cảnh báo trùng, lấp đúng khoảng trống.
- `tests/bot/services/` — logic tổng hợp với storage giả; test `wording.py` không lọt từ cấm.
- `tests/ml/` — **test chống rò rỉ**: features ngày D không đổi khi thêm dữ liệu sau D; feature ngẫu nhiên cho AUC ≈ 0,5; cố ý cài feature tương lai thì test phải bắt được.
- Gọi API thật chỉ chạy thủ công (`@pytest.mark.integration`).

---

## 14. Kế hoạch chuyển đổi từ code cũ

| Code cũ | Đích mới | Ghi chú |
|---|---|---|
| `config/settings.py`, `utils/minio.py`, `ingestion/storage.py`, `processing/utils.py` | `core/config.py`, `core/storage.py` | Gộp 4 cách tạo client thành 1 |
| `ingestion/price/vnstock_loader.py` | `pipelines/prices.py` | Viết lại, gọi Vietcap qua `sources/vci.py` |
| `ingestion/price/cleaner.py` | `pipelines/cleaning/price_cleaner.py` | Giữ logic; bỏ điền ngày nghỉ lễ giả |
| `ingestion/price/realtime_ws.py` | `realtime/` | Viết lại theo kiến trúc mục 7 (adapter, state trong bộ nhớ, reconnect) |
| `ingestion/SSI/ssi_historical_scraper.py` | `pipelines/news.py` + `realtime/sources/` | Giữ phần gọi API; sửa checkpoint khi lỗi |
| `processing/process_ssi.py` | `pipelines/cleaning/text_cleaner.py` | Thêm dedup `news_id` |
| `ingestion/SSI/ssi_news_content_crawler.py` | `pipelines/news_pdf.py` | Viết lại: tải PDF + trích xuất |
| `ingestion/bctc_vnstock/crawl_financials.py` | `pipelines/financials.py` | Sửa đọc danh mục mã, thêm `period`, ngày công bố |
| `ingestion/news/*` (CafeF) | — | Tạm bỏ; dùng SSI + công bố thông tin |
| `features/company_dna_clustering.ipynb` | `ml/similarity.py` + `notebooks/` | |
| `generate_tickers.py` | `scripts/generate_tickers.py` | |

Thứ tự thực hiện chi tiết: xem [PROJECT_PLAN.md](PROJECT_PLAN.md).
