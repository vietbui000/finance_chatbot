import pytest
from pydantic import ValidationError

from core.config import ROOT_DIR, Settings, get_settings


def test_defaults_are_local_and_safe(tmp_path):
    s = get_settings()
    assert s.storage_backend == "local"
    assert s.data_dir == tmp_path / "data"
    assert s.db_path == tmp_path / "data" / "app.db"
    assert s.telegram_bot_token is None


def test_admin_ids_parsed_from_csv(monkeypatch):
    monkeypatch.setenv("TELEGRAM_ADMIN_IDS", "111, 222;333")
    assert get_settings().telegram_admin_ids == [111, 222, 333]


def test_relative_data_dir_resolves_from_repo_root(monkeypatch):
    monkeypatch.setenv("DATA_DIR", "data")
    assert get_settings().data_dir == (ROOT_DIR / "data").resolve()


def test_minio_backend_requires_credentials(monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "minio")
    with pytest.raises(ValidationError):
        Settings()


def test_secret_not_shown_in_repr(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:abcdefSECRET")
    s = Settings()
    assert "abcdefSECRET" not in repr(s)
    assert s.telegram_bot_token.get_secret_value() == "123456:abcdefSECRET"


def test_unknown_env_vars_ignored(monkeypatch):
    monkeypatch.setenv("MINIO_BUCKET_RAW", "legacy")
    Settings()
