# Đăng ký finance_chatbot chạy cùng Windows (Task Scheduler) — chạy MỘT lần trong PowerShell:
#     powershell -ExecutionPolicy Bypass -File scripts\windows\install_task.ps1
# Gỡ:  Unregister-ScheduledTask -TaskName FinanceChatbot -Confirm:$false
#
# - Chạy khi bạn đăng nhập Windows (không cần quyền admin), cửa sổ ẩn (pythonw).
# - Tiến trình chết → Task Scheduler chạy lại sau 1 phút, tối đa 999 lần.
# - Máy ngủ/tắt: khi bật lại, lịch tự chạy bù task đã lỡ (jobs/scheduler.py).
# - Log: logs\app.log (bot + lịch), logs\jobs\<task>\ (từng task).

$ErrorActionPreference = "Stop"
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) { throw "Không thấy $pythonw — tạo .venv trước." }

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-m app.main" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "FinanceChatbot" -Action $action -Trigger $trigger -Settings $settings `
    -Description "Bot Telegram + lịch task cuối ngày (python -m app.main)" -Force | Out-Null
Write-Host "Đã đăng ký task FinanceChatbot. Chạy ngay: Start-ScheduledTask -TaskName FinanceChatbot"
