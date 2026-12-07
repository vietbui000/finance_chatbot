"""Client cho API tin doanh nghiệp công khai của SSI iBoard.

    GET https://iboard-api.ssi.com.vn/statistics/company/ssmi/company-news
        ?symbol=FPT&page=1&pageSize=100&fromDate=dd/mm/YYYY&toDate=dd/mm/YYYY&language=vi

Đặc điểm (đo 07/12/2026):
- Khoảng ngày tối đa ~180 ngày mỗi lần hỏi (365 ngày → HTTP 400); pageSize >= 10.
- Phản hồi: {"data": [...], "paging": {"total", "page", "pageSize"}}.
- Mỗi tin: newId, symbol, title, shortContent, fullContent (HTML, có link PDF), newsSource,
  sourceCode, newsSourceLink, categoryCode, createDate, updateDate, publicDate ("dd/mm/YYYY HH:MM:SS", giờ VN).
- SSI gần như không có tin năm 2021 (~5–25 tin/mã/nửa năm) — lỗ hổng ở nguồn, không phải lỗi tải.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

import httpx

from sources.http import ApiClient, ApiError

log = logging.getLogger(__name__)

URL = "https://iboard-api.ssi.com.vn/statistics/company/ssmi/company-news"
HEADERS = {
    "Origin": "https://iboard.ssi.com.vn",
    "Referer": "https://iboard.ssi.com.vn/",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Accept": "application/json",
}
MAX_WINDOW_DAYS = 180
PAGE_SIZE = 100


class SsiError(ApiError):
    pass


class SsiNewsClient(ApiClient):
    name = "SSI"
    error = SsiError

    def __init__(self, client: httpx.Client | None = None, *, min_interval: float = 0.3, max_retries: int = 3) -> None:
        super().__init__(
            client or httpx.Client(headers=HEADERS, timeout=30),
            min_interval=min_interval,
            max_retries=max_retries,
        )

    def _page(self, symbol: str, start: date, end: date, page: int) -> tuple[list[dict], int]:
        params = {
            "symbol": symbol,
            "page": page,
            "pageSize": PAGE_SIZE,
            "fromDate": start.strftime("%d/%m/%Y"),
            "toDate": end.strftime("%d/%m/%Y"),
            "language": "vi",
        }
        j = self._request("GET", URL, params=params)
        data = j.get("data") if isinstance(j, dict) else "?"
        if data is None:  # khoảng không có tin: SSI trả data=null, total=0
            data = []
        if not isinstance(data, list):
            raise SsiError(f"Phản hồi lạ cho {symbol}: {str(j)[:200]}")
        return data, int((j.get("paging") or {}).get("total") or 0)

    def company_news(self, symbol: str, start: date, end: date) -> list[dict]:
        """Mọi tin của một mã trong [start, end], tự chia khoảng ≤180 ngày và lật trang."""
        out: list[dict] = []
        a = start
        while a <= end:
            b = min(a + timedelta(days=MAX_WINDOW_DAYS - 1), end)
            page, got = 1, 0
            while True:
                items, total = self._page(symbol, a, b, page)
                out += items
                got += len(items)
                if not items or got >= total:
                    break
                page += 1
            a = b + timedelta(days=1)
        return out
