import pytest
from pydantic import SecretStr
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError

from core import schema
from core.config import Settings
from core.db import connect, database_url, get_engine, make_engine

TABLES = {"users", "watchlist", "portfolio", "alerts_sent", "news_inbox", "bars_1m", "job_runs"}


@pytest.fixture
def engine(tmp_path):
    eng = make_engine(f"sqlite+pysqlite:///{tmp_path / 'app.db'}")
    yield eng
    eng.dispose()


def test_creates_all_tables_idempotently(tmp_path):
    url = f"sqlite+pysqlite:///{tmp_path / 'app.db'}"
    make_engine(url).dispose()
    eng = make_engine(url)  # lần 2 không lỗi, không tạo lại
    assert TABLES <= set(inspect(eng).get_table_names())
    eng.dispose()


def test_default_engine_is_sqlite_in_data_dir(tmp_path):
    with connect() as conn:
        conn.execute(schema.users.insert().values(telegram_id=1))
    assert get_engine().dialect.name == "sqlite"
    assert (tmp_path / "data" / "app.db").exists()


def test_connect_rolls_back_on_error(engine):
    with pytest.raises(RuntimeError):
        with connect(engine) as conn:
            conn.execute(schema.users.insert().values(telegram_id=1))
            raise RuntimeError("boom")
    with connect(engine) as conn:
        assert conn.execute(select(func.count()).select_from(schema.users)).scalar() == 0


def test_constraints_enforced(engine):
    with pytest.raises(IntegrityError):  # khoá ngoại
        with connect(engine) as conn:
            conn.execute(schema.watchlist.insert().values(telegram_id=999, ticker="FPT"))
    with pytest.raises(IntegrityError):  # CHECK tier
        with connect(engine) as conn:
            conn.execute(schema.users.insert().values(telegram_id=1, tier="vip"))


def test_defaults_json_and_big_telegram_id(engine):
    big = 7_123_456_789  # ID Telegram vượt 2^31
    with connect(engine) as conn:
        conn.execute(schema.users.insert().values(telegram_id=big, settings={"lang": "vi"}))
        row = conn.execute(select(schema.users).where(schema.users.c.telegram_id == big)).one()
    assert row.tier == "public" and row.settings == {"lang": "vi"} and row.created_at is not None


def test_cascade_delete_user_data(engine):
    with connect(engine) as conn:
        conn.execute(schema.users.insert().values(telegram_id=1))
        conn.execute(schema.watchlist.insert().values(telegram_id=1, ticker="FPT"))
        conn.execute(schema.portfolio.insert().values(telegram_id=1, ticker="FPT", quantity=100))
        conn.execute(schema.users.delete().where(schema.users.c.telegram_id == 1))  # /xoadulieu
        for t in (schema.watchlist, schema.portfolio):
            assert conn.execute(select(func.count()).select_from(t)).scalar() == 0


def test_postgres_url_escapes_and_hides_password():
    s = Settings(_env_file=None, pg_host="db.example", pg_user="u", pg_password=SecretStr("p@ss!word"))
    url = database_url(s)
    assert url.drivername == "postgresql+psycopg" and url.database == "finance_bot"
    assert url.password == "p@ss!word"  # giữ nguyên, không cần tự mã hoá
    assert "p@ss!word" not in str(url) and "p%40ss" not in str(url)  # in ra thì bị che
    assert url.query["sslmode"] == "prefer"


def test_postgres_requires_credentials():
    with pytest.raises(ValueError):
        Settings(_env_file=None, pg_host="db.example")
