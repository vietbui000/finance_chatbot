# Chạy finance_chatbot trên Windows

```powershell
.venv\Scripts\python -m app.main               # bot + lịch task cuối ngày (cửa sổ phải mở)
.venv\Scripts\python -m app.main --only jobs   # chỉ lịch
.venv\Scripts\python -m jobs.run list          # task, lịch, trạng thái
.venv\Scripts\python -m jobs.run update_prices # chạy tay một task
```

## Tự chạy cùng Windows

```powershell
powershell -ExecutionPolicy Bypass -File scripts\windows\install_task.ps1
Start-ScheduledTask -TaskName FinanceChatbot     # chạy ngay, không cần đăng xuất
Get-ScheduledTaskInfo -TaskName FinanceChatbot   # lần chạy gần nhất, mã thoát
Stop-ScheduledTask -TaskName FinanceChatbot      # dừng
Unregister-ScheduledTask -TaskName FinanceChatbot -Confirm:$false  # gỡ
```

- Chạy khi đăng nhập, cửa sổ ẩn; tiến trình chết → chạy lại sau 1 phút.
- **Máy không bật liên tục cũng được:** mỗi lần khởi động, lịch chạy bù lần chạy gần nhất đã lỡ của mỗi task
  (vd. tắt máy lúc 15:30 → sáng hôm sau bật lên sẽ tải giá phiên hôm trước). Task hằng tuần (BCTC, sự kiện quyền,
  vài giờ) cũng chạy bù trong tuần, sau các task hằng ngày.
- Chỉ chạy **một** bản: bot Telegram long polling không cho hai tiến trình cùng token (lỗi `Conflict`).
  Đã cài task thì đừng chạy thêm `python -m bot.main` / `app.main` bằng tay.
- Log: `logs\app.log` (xoay vòng mỗi ngày, giữ 14 ngày), `logs\jobs\<task>\`.
