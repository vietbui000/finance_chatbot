"""Lớp gọi API dùng chung: giới hạn tốc độ + tự thử lại khi lỗi mạng / 429 / 5xx.

Lỗi 4xx khác (sai tham số) báo ngay bằng exception — không "nuốt" lỗi rồi dừng im lặng
như code cũ (legacy/ingestion/SSI), vì thế mới thiếu dữ liệu mà không ai biết.
"""

from __future__ import annotations

import logging
import time

import httpx

log = logging.getLogger(__name__)

RETRY_STATUS = (429, 500, 502, 503, 504)


class ApiError(RuntimeError):
    pass


class ApiClient:
    name = "API"
    error: type[ApiError] = ApiError

    def __init__(self, client: httpx.Client, *, min_interval: float = 0.5, max_retries: int = 3) -> None:
        self._client = client
        self.min_interval = min_interval
        self.max_retries = max_retries
        self._last_call = 0.0

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _request(self, method: str, url: str, **kwargs) -> object:
        for attempt in range(1, self.max_retries + 1):
            wait = self.min_interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()
            try:
                r = self._client.request(method, url, **kwargs)
            except httpx.TransportError as e:
                err = f"lỗi mạng: {e}"
            else:
                if r.status_code == 200:
                    return r.json()
                err = f"HTTP {r.status_code}: {r.text[:200]}"
                if r.status_code not in RETRY_STATUS:
                    raise self.error(f"{method} {url} → {err}")
            if attempt == self.max_retries:
                raise self.error(f"{method} {url} thất bại sau {attempt} lần — {err}")
            backoff = 2**attempt
            log.warning("%s %s (lần %d), thử lại sau %ds", self.name, err, attempt, backoff)
            time.sleep(backoff)
        raise AssertionError("unreachable")
