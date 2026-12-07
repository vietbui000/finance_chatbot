"""Cấu hình duy nhất của dự án — chỉ module này đọc `.env`.

Dùng:  from core.config import get_settings;  s = get_settings()
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",  # .env cũ còn nhiều biến của code legacy
    )

    environment: Literal["development", "production", "test"] = "development"
    log_level: str = "INFO"

    # Telegram — chỉ bắt buộc khi chạy bot (kiểm tra ở bot/main.py)
    telegram_bot_token: SecretStr | None = None
    telegram_admin_ids: Annotated[list[int], NoDecode] = Field(default_factory=list)

    # Lưu trữ
    data_dir: Path = ROOT_DIR / "data"
    storage_backend: Literal["local", "minio"] = "local"

    # MinIO — tuỳ chọn (sao lưu, đọc dữ liệu cũ, hoặc backend chính)
    minio_endpoint: str | None = None
    minio_access_key: SecretStr | None = None
    minio_secret_key: SecretStr | None = None
    minio_secure: bool = True
    minio_bucket: str | None = None
    minio_prefix: str = ""  # thư mục con trong bucket, khi dùng chung bucket với dữ liệu khác

    # PostgreSQL — có PG_HOST thì dùng Postgres, không thì SQLite data/app.db
    pg_host: str | None = None
    pg_port: int = 5432
    pg_user: str | None = None
    pg_password: SecretStr | None = None
    pg_database: str = "finance_bot"
    pg_sslmode: Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"] = "prefer"

    # Nguồn dữ liệu
    price_source: Literal["vci_poll", "ssi_fc", "dnse"] = "vci_poll"
    price_delay_minutes: int = Field(default=15, ge=0)

    # OCR (Windows)
    tesseract_cmd: str | None = None
    poppler_path: str | None = None

    @field_validator("telegram_admin_ids", mode="before")
    @classmethod
    def _split_ids(cls, v: object) -> object:
        if isinstance(v, str):
            return [int(x) for x in v.replace(";", ",").split(",") if x.strip()]
        if isinstance(v, int):
            return [v]
        return v

    @field_validator("data_dir")
    @classmethod
    def _abs_data_dir(cls, v: Path) -> Path:
        return v if v.is_absolute() else (ROOT_DIR / v).resolve()

    @property
    def minio_configured(self) -> bool:
        return bool(self.minio_endpoint and self.minio_access_key and self.minio_secret_key)

    @model_validator(mode="after")
    def _check_backend(self) -> Settings:
        if self.storage_backend == "minio" and not (self.minio_configured and self.minio_bucket):
            raise ValueError(
                "STORAGE_BACKEND=minio cần MINIO_ENDPOINT, MINIO_ACCESS_KEY, MINIO_SECRET_KEY, MINIO_BUCKET"
            )
        if self.pg_host and not (self.pg_user and self.pg_password):
            raise ValueError("PG_HOST đã đặt thì cần cả PG_USER và PG_PASSWORD")
        return self

    @property
    def use_postgres(self) -> bool:
        return bool(self.pg_host)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
