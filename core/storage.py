"""Kho file dữ liệu (ARCHITECTURE §4.1): backend `local` (mặc định) hoặc `minio`.

Dùng:
    from core.storage import get_storage
    from core import paths
    st = get_storage()
    st.write_parquet(paths.price_processed("FPT"), df)
    df = st.read_parquet(paths.price_processed("FPT"))
"""

from __future__ import annotations

import io
import json
import os
import tempfile
from abc import ABC, abstractmethod
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import pandas as pd

from core.config import Settings, get_settings

if TYPE_CHECKING:
    from minio import Minio


def _check_key(key: str) -> str:
    p = PurePosixPath(key)
    if not key or p.is_absolute() or ".." in p.parts or "\\" in key:
        raise ValueError(f"Key không hợp lệ: {key!r}")
    return str(p)


class Storage(ABC):
    @abstractmethod
    def read_bytes(self, key: str) -> bytes: ...

    @abstractmethod
    def write_bytes(self, key: str, data: bytes) -> None: ...

    @abstractmethod
    def exists(self, key: str) -> bool: ...

    @abstractmethod
    def list(self, prefix: str = "") -> Iterator[str]:
        """Liệt kê key (đệ quy) bắt đầu bằng `prefix`."""

    @abstractmethod
    def delete(self, key: str) -> None: ...

    def sizes(self, prefix: str = "") -> dict[str, int]:
        """{key: số byte} — để so sánh hai kho mà không phải tải nội dung."""
        return {k: len(self.read_bytes(k)) for k in self.list(prefix)}

    # ----- tiện ích -----
    def read_parquet(self, key: str, **kwargs: Any) -> pd.DataFrame:
        return pd.read_parquet(io.BytesIO(self.read_bytes(key)), **kwargs)

    def write_parquet(self, key: str, df: pd.DataFrame) -> None:
        buf = io.BytesIO()
        df.to_parquet(buf, index=False)
        self.write_bytes(key, buf.getvalue())

    def read_json(self, key: str) -> Any:
        return json.loads(self.read_bytes(key).decode("utf-8"))

    def write_json(self, key: str, obj: Any) -> None:
        self.write_bytes(key, json.dumps(obj, ensure_ascii=False, indent=2, default=str).encode("utf-8"))


class LocalStorage(Storage):
    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        return self.root / _check_key(key)

    def read_bytes(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def write_bytes(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Ghi ra file tạm rồi đổi tên: không bao giờ để lại file dở dang
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def list(self, prefix: str = "") -> Iterator[str]:
        if not self.root.exists():
            return
        base = self.root / prefix.rsplit("/", 1)[0] if "/" in prefix else self.root
        if not base.exists():
            return
        for p in sorted(base.rglob("*")):
            if p.is_file() and not p.name.endswith(".tmp"):
                key = p.relative_to(self.root).as_posix()
                if key.startswith(prefix):
                    yield key

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def sizes(self, prefix: str = "") -> dict[str, int]:
        return {k: self._path(k).stat().st_size for k in self.list(prefix)}


class MinioStorage(Storage):
    """Lưu trong `bucket`, dưới thư mục con `prefix` (nếu có) — để dùng chung bucket với dữ liệu khác.

    Key bên ngoài luôn là key tương đối (vd. processed/prices/FPT.parquet); prefix được
    thêm vào khi gọi MinIO và bỏ đi khi liệt kê, nên phần còn lại của code không cần biết.
    """

    def __init__(self, client: Minio, bucket: str, prefix: str = "") -> None:
        self.client = client
        self.bucket = bucket
        prefix = prefix.strip("/")
        self.prefix = f"{_check_key(prefix)}/" if prefix else ""

    def _obj(self, key: str) -> str:
        return self.prefix + _check_key(key)

    def read_bytes(self, key: str) -> bytes:
        resp = self.client.get_object(self.bucket, self._obj(key))
        try:
            return resp.read()
        finally:
            resp.close()
            resp.release_conn()

    def write_bytes(self, key: str, data: bytes) -> None:
        self.client.put_object(self.bucket, self._obj(key), io.BytesIO(data), length=len(data))

    def exists(self, key: str) -> bool:
        from minio.error import S3Error

        try:
            self.client.stat_object(self.bucket, self._obj(key))
            return True
        except S3Error as e:
            if e.code in {"NoSuchKey", "NoSuchObject"}:
                return False
            raise

    def list(self, prefix: str = "") -> Iterator[str]:
        for obj in self.client.list_objects(self.bucket, prefix=self.prefix + prefix, recursive=True):
            yield obj.object_name[len(self.prefix) :]

    def delete(self, key: str) -> None:
        self.client.remove_object(self.bucket, self._obj(key))

    def sizes(self, prefix: str = "") -> dict[str, int]:
        objs = self.client.list_objects(self.bucket, prefix=self.prefix + prefix, recursive=True)
        return {o.object_name[len(self.prefix) :]: o.size for o in objs}


def minio_client(settings: Settings | None = None) -> Minio:
    from minio import Minio

    s = settings or get_settings()
    if not s.minio_configured:
        raise RuntimeError("Chưa cấu hình MINIO_ENDPOINT / MINIO_ACCESS_KEY / MINIO_SECRET_KEY trong .env")
    import urllib3

    endpoint = s.minio_endpoint.removeprefix("https://").removeprefix("http://").rstrip("/")
    # Pool mặc định của minio chỉ giữ 10 kết nối; pipeline đọc/ghi 16 luồng song song.
    http = urllib3.PoolManager(
        maxsize=32,
        timeout=urllib3.Timeout(connect=10, read=120),
        retries=urllib3.Retry(total=3, backoff_factor=0.5, status_forcelist=[500, 502, 503, 504]),
    )
    return Minio(
        endpoint,
        access_key=s.minio_access_key.get_secret_value(),
        secret_key=s.minio_secret_key.get_secret_value(),
        secure=s.minio_secure,
        http_client=http,
    )


@lru_cache(maxsize=1)
def get_storage() -> Storage:
    s = get_settings()
    if s.storage_backend == "minio":
        return MinioStorage(minio_client(s), s.minio_bucket, s.minio_prefix)
    return LocalStorage(s.data_dir)
