"""Tải file PDF đính kèm tin (máy chủ FiinGroup/StoxPlus mà SSI trỏ tới).

    with PdfClient() as c:
        data = c.fetch("https://cmsv5.fiingroup.vn/medialib/...pdf")   # bytes, hoặc PdfFetchError

Giới hạn tốc độ theo từng máy chủ (≥ 0,5 s/request, ARCHITECTURE §5), thử lại 3 lần (2 s → 4 s → 8 s) khi lỗi
mạng / 429 / 5xx. Mẫu 200 PDF (12/2026): 0% link chết, PDF lớn nhất 26 MB.
"""

from __future__ import annotations

import logging
import threading
import time
from urllib.parse import urlsplit

import httpx

log = logging.getLogger(__name__)

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Accept": "application/pdf,*/*"}
RETRY_STATUS = (429, 500, 502, 503, 504)
MAX_BYTES = 50_000_000


class PdfFetchError(RuntimeError):
    """`kind`: not_found | http_error | not_pdf | too_large (không thử lại) · fetch_error (thử lại lần chạy sau)."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind

    @property
    def retryable(self) -> bool:
        return self.kind == "fetch_error"


class PdfClient:
    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        min_interval: float = 0.5,
        max_retries: int = 3,
        max_bytes: int = MAX_BYTES,
    ) -> None:
        self._client = client or httpx.Client(headers=HEADERS, timeout=60, follow_redirects=True)
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.max_bytes = max_bytes
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> PdfClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _wait_turn(self, host: str) -> None:
        """Giữ khoảng cách ≥ min_interval giữa hai request tới cùng máy chủ (an toàn khi nhiều luồng)."""
        while True:
            with self._lock:
                now = time.monotonic()
                wait = self._last.get(host, 0.0) + self.min_interval - now
                if wait <= 0:
                    self._last[host] = now
                    return
            time.sleep(wait)

    def fetch(self, url: str) -> bytes:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise PdfFetchError("http_error", f"URL không hợp lệ: {url!r}")
        err = ""
        for attempt in range(1, self.max_retries + 1):
            self._wait_turn(parts.netloc)
            try:
                with self._client.stream("GET", url) as r:
                    if r.status_code == 200:
                        return self._read(r, url)
                    err = f"HTTP {r.status_code}"
                    if r.status_code in (404, 410):
                        raise PdfFetchError("not_found", f"{url} → {err}")
                    if r.status_code not in RETRY_STATUS:
                        raise PdfFetchError("http_error", f"{url} → {err}")
            except httpx.TransportError as e:
                err = f"lỗi mạng: {type(e).__name__}: {e}"
            if attempt < self.max_retries:
                log.warning("PDF %s (lần %d), thử lại sau %ds: %s", err, attempt, 2**attempt, url)
                time.sleep(2**attempt)
        raise PdfFetchError("fetch_error", f"{url} thất bại sau {self.max_retries} lần — {err}")

    def _read(self, r: httpx.Response, url: str) -> bytes:
        size = r.headers.get("content-length")
        if size and size.isdigit() and int(size) > self.max_bytes:
            raise PdfFetchError("too_large", f"{url}: {int(size) / 1e6:.1f} MB")
        buf = bytearray()
        for chunk in r.iter_bytes():
            buf += chunk
            if len(buf) > self.max_bytes:
                raise PdfFetchError("too_large", f"{url}: > {self.max_bytes / 1e6:g} MB")
        data = bytes(buf)
        if not data.lstrip()[:5].startswith(b"%PDF"):
            raise PdfFetchError("not_pdf", f"{url}: không phải PDF ({data[:20]!r})")
        return data
