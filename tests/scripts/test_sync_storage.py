import sqlite3

from core.storage import LocalStorage
from scripts.sync_storage import snapshot_db, sync


def _stores(tmp_path):
    return LocalStorage(tmp_path / "src"), LocalStorage(tmp_path / "dst")


def test_sync_copies_new_and_changed_only(tmp_path):
    src, dst = _stores(tmp_path)
    src.write_bytes("processed/prices/FPT.parquet", b"aaaa")
    src.write_bytes("processed/prices/VCB.parquet", b"bb")
    dst.write_bytes("processed/prices/VCB.parquet", b"bb")  # đã giống → bỏ qua
    dst.write_bytes("processed/prices/OLD.parquet", b"x")  # chỉ có ở đích → giữ nguyên

    rep = sync(src, dst)
    assert rep.copied == ["processed/prices/FPT.parquet"]
    assert rep.skipped == 1 and rep.bytes == 4 and not rep.failed
    assert dst.read_bytes("processed/prices/FPT.parquet") == b"aaaa"
    assert dst.exists("processed/prices/OLD.parquet")

    src.write_bytes("processed/prices/VCB.parquet", b"bbb")  # đổi kích thước → copy lại
    assert sync(src, dst).copied == ["processed/prices/VCB.parquet"]


def test_sync_dry_run_and_prefix(tmp_path):
    src, dst = _stores(tmp_path)
    src.write_bytes("raw/prices/FPT/2026-12-07.parquet", b"r")
    src.write_bytes("processed/prices/FPT.parquet", b"p")
    rep = sync(src, dst, "processed/", dry_run=True)
    assert rep.copied == ["processed/prices/FPT.parquet"]
    assert list(dst.list()) == []


def test_sync_skips_sqlite_files(tmp_path):
    src, dst = _stores(tmp_path)
    src.write_bytes("app.db", b"db")
    src.write_bytes("app.db-wal", b"wal")
    assert sync(src, dst).copied == []


def test_snapshot_db(tmp_path):
    db = tmp_path / "app.db"
    with sqlite3.connect(db) as c:
        c.execute("create table t (x)")
        c.execute("insert into t values (42)")
    snap = tmp_path / "snap.db"
    snap.write_bytes(snapshot_db(db))
    conn = sqlite3.connect(snap)
    assert conn.execute("select x from t").fetchone() == (42,)
    conn.close()
    assert snapshot_db(tmp_path / "missing.db") is None
