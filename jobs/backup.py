"""Sao lưu hằng đêm (ARCHITECTURE §11) — task `backup` của lịch, hoặc chạy tay `python -m jobs.backup`.

1. Database ứng dụng:
   - SQLite (`data/app.db`): bản chụp nhất quán (sqlite backup API) → kho chính `backup/app/{ngày}.db`,
     giữ KEEP_DAYS bản.
   - PostgreSQL: dùng `pg_dump` nếu có trên máy → `backup/app/{ngày}.sql`; không có thì bỏ qua và cảnh báo.
2. Khi kho chính là MinIO: kéo về máy (`data/`) bản sao các thư mục **không tải lại được** từ nguồn —
   tin (SSI chỉ giữ một phần lịch sử, tin cũ nhập từ dữ liệu cũ), kết quả OCR, danh mục mã, báo cáo.
   Giá/BCTC tải lại được nên không kéo (ổ C còn ít chỗ). Chỉ copy file mới hoặc đổi kích thước.

Lỗi → mã thoát 1 (lịch sẽ thử lại và báo admin).
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import subprocess
from datetime import date

from core import calendar
from core.config import Settings, get_settings
from core.storage import LocalStorage, Storage, get_storage
from scripts.sync_storage import snapshot_db, sync

log = logging.getLogger(__name__)

PREFIX = "backup/app/"
KEEP_DAYS = 14
MIRROR = ("processed/news/", "processed/news_pdf/", "processed/reference/", "reports/")


def backup_db(storage: Storage, settings: Settings, day: date) -> str | None:
    """Ghi bản sao database; trả về key đã ghi (None nếu bỏ qua)."""
    if settings.use_postgres:
        exe = shutil.which("pg_dump")
        if exe is None:
            log.warning("Database là PostgreSQL nhưng máy không có pg_dump — bỏ qua sao lưu database")
            return None
        env = {"PGPASSWORD": settings.pg_password.get_secret_value() if settings.pg_password else ""}
        cmd = [
            exe,
            "-h",
            settings.pg_host,
            "-p",
            str(settings.pg_port),
            "-U",
            settings.pg_user or "",
            "-d",
            settings.pg_database,
            "--no-owner",
            "--no-privileges",
        ]
        out = subprocess.run(cmd, capture_output=True, env={**os.environ, **env}, timeout=1800, check=False)
        if out.returncode != 0:
            raise RuntimeError(f"pg_dump lỗi: {out.stderr.decode(errors='replace')[-500:]}")
        data, key = out.stdout, f"{PREFIX}{day.isoformat()}.sql"
    else:
        data = snapshot_db(settings.db_path)
        if data is None:
            log.info("Chưa có %s — bỏ qua", settings.db_path)
            return None
        key = f"{PREFIX}{day.isoformat()}.db"
    storage.write_bytes(key, data)
    log.info("Đã sao lưu database (%.1f KB) → %s", len(data) / 1e3, key)
    return key


def prune(storage: Storage, keep: int = KEEP_DAYS) -> list[str]:
    """Giữ `keep` bản mới nhất (tên file theo ngày nên sắp xếp theo tên là theo thời gian)."""
    keys = sorted(storage.list(PREFIX))
    old = keys[:-keep] if len(keys) > keep else []
    for k in old:
        storage.delete(k)
    if old:
        log.info("Xoá %d bản sao lưu cũ", len(old))
    return old


def mirror(src: Storage, dst: Storage) -> int:
    failed = 0
    for prefix in MIRROR:
        rep = sync(src, dst, prefix)
        failed += len(rep.failed)
        log.info("Bản sao %s: %s", prefix, rep.summary())
    return failed


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-mirror", action="store_true", help="Chỉ sao lưu database")
    args = ap.parse_args(argv)
    setup_logging(to_file=False)

    s = get_settings()
    storage = get_storage()
    backup_db(storage, s, calendar.now().date())
    prune(storage)
    if s.storage_backend == "minio" and not args.no_mirror:
        if mirror(storage, LocalStorage(s.data_dir)):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
