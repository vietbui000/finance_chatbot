"""Client cho API công khai của Vietcap (VCI) — giá OHLCV và danh sách mã theo nhóm.

Thay cho thư viện vnstock (bị PyPI cách ly từ 09/2026). Chỉ dùng hai endpoint
mà trang trading.vietcap.com.vn tự gọi:

- POST chart/OHLCChart/gap         → nến ngày/giờ/phút, nhiều mã một lần
- GET  price/symbols/getByGroup    → danh sách mã của VN30, HOSE, HNX, UPCOM...

Lưu ý:
- Giá cổ phiếu là **giá đã điều chỉnh** theo cổ tức/chia tách (đơn vị: đồng).
  Mỗi lần có sự kiện quyền, toàn bộ lịch sử trước đó thay đổi.
- Chỉ số tính bằng điểm. Ký hiệu phân biệt hoa thường: VNINDEX, VN30, HNXIndex.
- Nến của phiên đang diễn ra cũng được trả về — bên gọi tự quyết định có giữ không.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta
from typing import Literal

import httpx
import pandas as pd

from core.calendar import TZ

log = logging.getLogger(__name__)

BASE_URL = "https://trading.vietcap.com.vn/api/"
HEADERS = {
    "Referer": "https://trading.vietcap.com.vn/",
    "Origin": "https://trading.vietcap.com.vn",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
    "Accept": "application/json",
}
TimeFrame = Literal["ONE_MINUTE", "ONE_HOUR", "ONE_DAY"]
OHLCV_COLUMNS = ["symbol", "date", "open", "high", "low", "close", "volume", "value"]


class VciError(RuntimeError):
    pass


class VciClient:
    """Gọi API Vietcap có giới hạn tốc độ và tự thử lại khi lỗi mạng / 429 / 5xx."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        min_interval: float = 0.5,
        max_retries: int = 3,
        batch_size: int = 30,
        timeout: float = 60.0,
    ) -> None:
        self._client = client or httpx.Client(base_url=BASE_URL, headers=HEADERS, timeout=timeout)
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.batch_size = batch_size
        self._last_call = 0.0

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> VciClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---------- HTTP ----------
    def _request(self, method: str, url: str, **kwargs) -> object:
        for attempt in range(1, self.max_retries + 1):
            wait = self.min_interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()
            try:
                r = self._client.request(method, url, **kwargs)
            except httpx.TransportError as e:
                err: str = f"lỗi mạng: {e}"
            else:
                if r.status_code == 200:
                    return r.json()
                err = f"HTTP {r.status_code}: {r.text[:200]}"
                if r.status_code not in (429, 500, 502, 503, 504):
                    raise VciError(f"{method} {url} → {err}")
            if attempt == self.max_retries:
                raise VciError(f"{method} {url} thất bại sau {attempt} lần — {err}")
            backoff = 2**attempt
            log.warning("VCI %s (lần %d), thử lại sau %ds", err, attempt, backoff)
            time.sleep(backoff)
        raise AssertionError("unreachable")

    # ---------- API ----------
    def group(self, name: str) -> list[str]:
        """Danh sách mã của một nhóm: VN30, VN100, HOSE, HNX, UPCOM..."""
        data = self._request("GET", "price/symbols/getByGroup", params={"group": name})
        if not isinstance(data, list):
            raise VciError(f"Phản hồi lạ cho nhóm {name}: {str(data)[:200]}")
        return sorted({row["symbol"] for row in data if row.get("symbol")})

    def ohlcv(
        self,
        symbols: Iterable[str],
        start: date,
        end: date | None = None,
        timeframe: TimeFrame = "ONE_DAY",
    ) -> pd.DataFrame:
        """Nến OHLCV cho nhiều mã, gộp thành một bảng dài (symbol, date, ...).

        `date` là ngày giao dịch (giờ VN) với khung ngày, hoặc thời điểm (tz VN) với khung giờ/phút.
        """
        syms = list(dict.fromkeys(symbols))
        end = end or datetime.now(TZ).date()
        t_from = int(datetime.combine(start, datetime.min.time(), TZ).timestamp())
        t_to = int(datetime.combine(end + timedelta(days=1), datetime.min.time(), TZ).timestamp())
        frames = []
        for batch in _chunks(syms, self.batch_size):
            payload = {"timeFrame": timeframe, "symbols": batch, "from": t_from, "to": t_to}
            data = self._request("POST", "chart/OHLCChart/gap", json=payload)
            frames.append(parse_ohlcv(data, daily=timeframe == "ONE_DAY"))
        df = pd.concat(frames, ignore_index=True) if frames else _empty()
        missing = set(syms) - set(df["symbol"])
        if missing:
            log.info("VCI không có dữ liệu cho: %s", ", ".join(sorted(missing)))
        return df


def parse_ohlcv(data: object, *, daily: bool = True) -> pd.DataFrame:
    """Chuyển phản hồi dạng cột (o/h/l/c/v/t) thành bảng dài."""
    if not isinstance(data, list):
        raise VciError(f"Phản hồi OHLC lạ: {str(data)[:200]}")
    frames = []
    for item in data:
        t = item.get("t") or []
        if not t:
            continue
        ts = pd.to_datetime(pd.Series(t, dtype="int64"), unit="s", utc=True).dt.tz_convert(TZ)
        n = len(t)
        df = pd.DataFrame(
            {
                "symbol": item["symbol"],
                "date": ts.dt.tz_localize(None).dt.normalize() if daily else ts,
                "open": pd.Series(item["o"], dtype="float64"),
                "high": pd.Series(item["h"], dtype="float64"),
                "low": pd.Series(item["l"], dtype="float64"),
                "close": pd.Series(item["c"], dtype="float64"),
                "volume": pd.Series(item.get("v") or [None] * n, dtype="float64"),
                "value": pd.Series(item.get("accumulatedValue") or [None] * n, dtype="float64"),
            }
        )
        frames.append(df)
    if not frames:
        return _empty()
    return pd.concat(frames, ignore_index=True)[OHLCV_COLUMNS]


def _empty() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype="float64") for c in OHLCV_COLUMNS}).astype(
        {"symbol": "object", "date": "datetime64[ns]"}
    )


def _chunks(seq: Sequence[str], n: int) -> Iterable[list[str]]:
    for i in range(0, len(seq), n):
        yield list(seq[i : i + n])
