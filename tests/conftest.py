import pytest

from core import config


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch, tmp_path):
    """Không đọc .env thật; DATA_DIR trỏ vào thư mục tạm."""
    for var in list(__import__("os").environ):
        if var.startswith(("MINIO_", "TELEGRAM_", "STORAGE_", "DATA_DIR", "PG_")):
            monkeypatch.delenv(var, raising=False)
    monkeypatch.setitem(config.Settings.model_config, "env_file", None)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENVIRONMENT", "test")
    config.get_settings.cache_clear()
    _clear_engine()
    _clear_storage()
    yield
    config.get_settings.cache_clear()
    _clear_engine()
    _clear_storage()


def _clear_storage():
    """get_storage() được nhớ: không xoá thì test sau ghi vào thư mục dữ liệu của test trước."""
    from core import storage

    storage.get_storage.cache_clear()
    storage.get_cached_storage.cache_clear()


def _clear_engine():
    from core import db

    if db.get_engine.cache_info().currsize:
        db.get_engine().dispose()
    db.get_engine.cache_clear()
