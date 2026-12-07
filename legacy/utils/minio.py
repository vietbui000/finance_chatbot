from minio import Minio
from config.settings import settings

minio_client = Minio(
    endpoint=settings.minio.endpoint.replace("http://", "").replace("https://", ""),
    access_key=settings.minio.access_key,
    secret_key=settings.minio.secret_key,
    secure=False
)