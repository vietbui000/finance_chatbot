import sqlite3

import pytest

from core.db import backup, connect, open_db

TABLES = {"users", "watchlist", "portfolio", "alerts_sent", "news_inbox", "bars_1m", "job_runs"}


def _tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_migrations_create_all_tables(tmp_path):
    conn = open_db(tmp_path / "app.db")
    assert TABLES <= _tables(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()


def test_reopen_is_idempotent(tmp_path):
    open_db(tmp_path / "app.db").close()
    conn = open_db(tmp_path / "app.db")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    conn.close()


def test_default_path_from_settings(tmp_path):
    with connect() as conn:
        conn.execute("INSERT INTO users(telegram_id) VALUES (1)")
    assert (tmp_path / "data" / "app.db").exists()


def test_connect_rolls_back_on_error(tmp_path):
    db = tmp_path / "app.db"
    with pytest.raises(RuntimeError):
        with connect(db) as conn:
            conn.execute("INSERT INTO users(telegram_id) VALUES (1)")
            raise RuntimeError("boom")
    with connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0


def test_constraints_enforced(tmp_path):
    db = tmp_path / "app.db"
    with pytest.raises(sqlite3.IntegrityError):  # khoá ngoại
        with connect(db) as conn:
            conn.execute("INSERT INTO watchlist(telegram_id, ticker) VALUES (999, 'FPT')")
    with pytest.raises(sqlite3.IntegrityError):  # CHECK tier
        with connect(db) as conn:
            conn.execute("INSERT INTO users(telegram_id, tier) VALUES (1, 'vip')")


def test_cascade_delete_user_data(tmp_path):
    db = tmp_path / "app.db"
    with connect(db) as conn:
        conn.execute("INSERT INTO users(telegram_id) VALUES (1)")
        conn.execute("INSERT INTO watchlist(telegram_id, ticker) VALUES (1, 'FPT')")
        conn.execute("INSERT INTO portfolio(telegram_id, ticker, quantity) VALUES (1, 'FPT', 100)")
        conn.execute("DELETE FROM users WHERE telegram_id = 1")  # /xoadulieu
        assert conn.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM portfolio").fetchone()[0] == 0


def test_backup(tmp_path):
    db = tmp_path / "app.db"
    with connect(db) as conn:
        conn.execute("INSERT INTO users(telegram_id) VALUES (7)")
    backup(tmp_path / "bk" / "app.db", db)
    with connect(tmp_path / "bk" / "app.db") as conn:
        assert conn.execute("SELECT telegram_id FROM users").fetchone()[0] == 7
