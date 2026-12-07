import pytest

from core import config


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch, tmp_path):
    """Không đọc .env thật; DATA_DIR trỏ vào thư mục tạm."""
    for var in list(__import__("os").environ):
        if var.startswith(("MINIO_", "TELEGRAM_", "STORAGE_", "DATA_DIR")):
            monkeypatch.delenv(var, raising=False)
    monkeypatch.setitem(config.Settings.model_config, "env_file", None)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ENVIRONMENT", "test")
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()
