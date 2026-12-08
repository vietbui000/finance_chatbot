"""Task giả cho test bộ chạy: `python -m tests.jobs.fake_task ok|warn|fail|sleep|secret`."""

import logging
import sys
import time

from core.log import setup_logging

if __name__ == "__main__":
    setup_logging(to_file=False)
    log = logging.getLogger("fake")
    mode = sys.argv[1]
    log.info("bắt đầu %s", mode)
    if mode == "warn":
        log.warning("Lỗi tải: AAA, BBB")
    if mode == "fail":
        raise RuntimeError("hỏng rồi")
    if mode == "secret":
        raise RuntimeError("password=hunter2 token 123456789:ABCdefGHIjklMNOpqrSTUvwxYZ0123456789")
    if mode == "sleep":
        time.sleep(30)
    log.info("Xong")
