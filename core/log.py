"""Cấu hình logging chung. Gọi `setup_logging()` một lần ở điểm khởi động."""

from __future__ import annotations

import logging
import logging.handlers
import re
import sys

from core.config import ROOT_DIR, get_settings

LOG_DIR = ROOT_DIR / "logs"
_FMT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

# Che giá trị nhạy cảm nếu lỡ lọt vào log (token Telegram, khoá dạng key=value)
_REDACT = [
    # Không dùng \b ở đầu: trong URL token đứng liền sau chữ "bot" (…/bot123456:AA…/getMe)
    (re.compile(r"(?<!\d)\d{6,12}:[A-Za-z0-9_-]{30,}"), "<telegram-token>"),
    (re.compile(r"(?i)\b(secret|password|passwd|token|access_key|secret_key)(\s*[=:]\s*)\S+"), r"\1\2***"),
]


def redact(text: str) -> str:
    for pat, repl in _REDACT:
        text = pat.sub(repl, text)
    return text


class RedactFilter(logging.Filter):
    """Che bí mật trong nội dung log *và* traceback (lỗi mạng hay kèm URL chứa token)."""

    _fmt = logging.Formatter()

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg, record.args = redact(record.getMessage()), None
        if record.exc_info:
            record.exc_text = redact(self._fmt.formatException(record.exc_info))
            record.exc_info = None  # formatter sẽ dùng exc_text đã che
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True


def setup_logging(level: str | None = None, to_file: bool = True) -> None:
    root = logging.getLogger()
    root.setLevel((level or get_settings().log_level).upper())
    for h in list(root.handlers):
        root.removeHandler(h)

    # Console Windows mặc định cp1252 → tiếng Việt bị lỗi; ép UTF-8 nếu luồng cho phép.
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    # pythonw (chạy ẩn qua Task Scheduler) không có console: sys.stderr là None → chỉ ghi file
    handlers: list[logging.Handler] = [logging.StreamHandler()] if sys.stderr is not None else []
    if to_file:
        LOG_DIR.mkdir(exist_ok=True)
        handlers.append(
            logging.handlers.TimedRotatingFileHandler(
                LOG_DIR / "app.log", when="midnight", backupCount=14, encoding="utf-8"
            )
        )
    for h in handlers:
        h.setFormatter(logging.Formatter(_FMT))
        h.addFilter(RedactFilter())
        root.addHandler(h)

    # Thư viện ồn ào
    for name in ("httpx", "urllib3", "apscheduler", "telegram.ext"):
        logging.getLogger(name).setLevel(logging.WARNING)
