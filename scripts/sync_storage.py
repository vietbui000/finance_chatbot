"""Đồng bộ dữ liệu giữa thư mục `data/` trên máy và MinIO.

    python -m scripts.sync_storage push              # máy → MinIO (sao lưu)
    python -m scripts.sync_storage pull              # MinIO → máy (vd. khi chuyển sang Oracle)
    python -m scripts.sync_storage push --dry-run    # chỉ liệt kê, không copy
    python -m scripts.sync_storage push --prefix processed/

- Chỉ copy file chưa có ở đích hoặc khác kích thước. Không bao giờ xoá file ở đích.
- `app.db` (SQLite) không copy trực tiếp vì có thể đang được ghi: khi `push`, tạo bản
  chụp nhất quán bằng sqlite backup API rồi đưa lên `backup/app.db`.
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from core.config import get_settings
from core.storage import LocalStorage, MinioStorage, Storage, minio_client

log = logging.getLogger(__name__)

DB_BACKUP_KEY = "backup/app.db"
_SKIP_SUFFIXES = (".tmp", ".db", ".db-wal", ".db-shm", ".db-journal")


@dataclass
class SyncReport:
    copied: list[str] = field(default_factory=list)
    skipped: int = 0  # đã giống ở đích
    bytes: int = 0
    failed: dict[str, str] = field(default_factory=dict)

    def summary(self) -> str:
        return (
            f"copy {len(self.copied)} file ({self.bytes / 1e6:.1f} MB), "
            f"bỏ qua {self.skipped} file đã giống, lỗi {len(self.failed)}"
        )


def plan(src: Storage, dst: Storage, prefix: str = "") -> tuple[dict[str, int], int]:
    """File cần copy {key: size} và số file đã giống nhau."""
    s = {k: n for k, n in src.sizes(prefix).items() if not k.endswith(_SKIP_SUFFIXES)}
    d = dst.sizes(prefix)
    todo = {k: n for k, n in s.items() if d.get(k) != n}
    return todo, len(s) - len(todo)


def sync(src: Storage, dst: Storage, prefix: str = "", *, dry_run: bool = False, workers: int = 8) -> SyncReport:
    todo, same = plan(src, dst, prefix)
    rep = SyncReport(skipped=same)
    if dry_run:
        rep.copied = sorted(todo)
        rep.bytes = sum(todo.values())
        return rep

    def copy(key: str) -> tuple[str, int, str | None]:
        try:
            data = src.read_bytes(key)
            dst.write_bytes(key, data)
            return key, len(data), None
        except Exception as e:  # một file lỗi không làm dừng cả đợt
            return key, 0, f"{type(e).__name__}: {e}"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for key, n, err in pool.map(copy, sorted(todo)):
            if err:
                rep.failed[key] = err
                log.warning("Lỗi copy %s: %s", key, err)
            else:
                rep.copied.append(key)
                rep.bytes += n
    return rep


def snapshot_db(db_path: Path) -> bytes | None:
    """Bản chụp nhất quán của SQLite (an toàn cả khi bot đang ghi)."""
    if not db_path.exists():
        return None
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "app.db"
        src, dst = sqlite3.connect(db_path), sqlite3.connect(out)
        try:
            src.backup(dst)
        finally:
            dst.close()  # `with connect()` chỉ commit, không đóng — phải đóng trước khi đọc/xoá file
            src.close()
        return out.read_bytes()


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("direction", choices=["push", "pull"])
    ap.add_argument("--prefix", default="", help="Chỉ đồng bộ key bắt đầu bằng chuỗi này, vd. processed/")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    setup_logging(to_file=False)
    s = get_settings()
    if not (s.minio_configured and s.minio_bucket):
        raise SystemExit("Cần MINIO_ENDPOINT, MINIO_ACCESS_KEY, MINIO_SECRET_KEY, MINIO_BUCKET trong .env")
    local = LocalStorage(s.data_dir)
    remote = MinioStorage(minio_client(s), s.minio_bucket, s.minio_prefix)
    where = f"{s.minio_bucket}/{s.minio_prefix}".rstrip("/")
    src, dst = (local, remote) if args.direction == "push" else (remote, local)
    log.info("%s: %s → %s", args.direction, *(("data/", where) if args.direction == "push" else (where, "data/")))

    rep = sync(src, dst, args.prefix, dry_run=args.dry_run)
    log.info("%s%s", "[thử] " if args.dry_run else "", rep.summary())

    if args.direction == "push" and not args.dry_run and not args.prefix:
        data = snapshot_db(s.db_path)
        if data is not None:
            remote.write_bytes(DB_BACKUP_KEY, data)
            log.info("Đã sao lưu app.db (%.1f KB) → %s", len(data) / 1e3, DB_BACKUP_KEY)
    if rep.failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
