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
    (re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"), "<telegram-token>"),
    (re.compile(r"(?i)\b(secret|password|passwd|token|access_key|secret_key)(\s*[=:]\s*)\S+"), r"\1\2***"),
]


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        for pat, repl in _REDACT:
            msg = pat.sub(repl, msg)
        record.msg, record.args = msg, None
        return True


def setup_logging(level: str | None = None, to_file: bool = True) -> None:
    root = logging.getLogger()
    root.setLevel((level or get_settings().log_level).upper())
    for h in list(root.handlers):
        root.removeHandler(h)

    # Console Windows mặc định cp1252 → tiếng Việt bị lỗi; ép UTF-8 nếu luồng cho phép.
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    handlers: list[logging.Handler] = [logging.StreamHandler()]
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
