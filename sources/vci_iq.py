"""Client cho API báo cáo tài chính của Vietcap IQ (iq.vietcap.com.vn).

Các endpoint mà trang Vietcap IQ tự gọi, không cần đăng nhập:

- GET company/{MÃ}/financial-statement?section=...  → số liệu theo năm và theo quý
  (section: BALANCE_SHEET, INCOME_STATEMENT, CASH_FLOW, NOTE)
- GET company/{MÃ}/financial-statement/metrics       → tên chỉ tiêu (Việt/Anh), cấp, chỉ tiêu cha
- GET company/{MÃ}/statistics-financial              → chỉ số tính theo 4 quý gần nhất (P/E, ROE...)

Lưu ý (kiểm tra 07/12/2026):
- Lịch sử chỉ có **từ 2018**; tham số kiểu fromYear/size không có tác dụng.
- Mỗi kỳ có `publicDate` (ngày công bố), `createDate`, `updateDate`. Số liệu là bản mới nhất
  (đã kiểm toán / điều chỉnh), nên chỉ được coi là "đã biết" từ `publicDate`.
- `lengthReport`: 1–4 = quý, 5 = cả năm.
- Bộ chỉ tiêu khác nhau theo loại doanh nghiệp (thường, ngân hàng, chứng khoán, bảo hiểm);
  mã chỉ tiêu không dùng được trả về 0.
- Mã không tồn tại → `data: null`; quỹ/ETF → danh sách rỗng.

Sự kiện quyền (kiểm tra 07/12/2026):
- GET events?ticker=&fromDate=YYYYMMDD&toDate=YYYYMMDD&eventCode=DIV,ISS&page=&size=
  → phân trang kiểu Spring (`content`, `last`); lịch sử từ ~2007. Có cả sự kiện có
  ngày GDKHQ trong tương lai.
- Danh sách không có giá phát hành quyền mua; GET events/{id} có `issueVolumn`,
  `totalValue` (→ giá = totalValue / issueVolumn) và `issueMethodCode`.
- Gọi dồn dập (~100 request liên tục) bị chặn IP hàng chục phút → giữ ≥ 1 giây/request.
"""

from __future__ import annotations

from datetime import date

import httpx

from sources.http import ApiClient, ApiError
from sources.vci import HEADERS

BASE_URL = "https://iq.vietcap.com.vn/api/iq-insight-service/v1/"
EVENTS_START = date(2000, 1, 1)
EVENTS_PAGE_SIZE = 100
SECTIONS = ("BALANCE_SHEET", "INCOME_STATEMENT", "CASH_FLOW", "NOTE")


class VciIqError(ApiError):
    pass


class VciIqClient(ApiClient):
    name = "VCI-IQ"
    error = VciIqError

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        min_interval: float = 0.5,
        max_retries: int = 3,
        timeout: float = 60.0,
    ) -> None:
        super().__init__(
            client or httpx.Client(base_url=BASE_URL, headers=HEADERS, timeout=timeout),
            min_interval=min_interval,
            max_retries=max_retries,
        )

    def _data(self, path: str, **params: str) -> object:
        body = self._request("GET", path, params=params or None)
        if not isinstance(body, dict) or not body.get("successful", False):
            raise VciIqError(f"{path} → phản hồi lạ: {str(body)[:200]}")
        return body.get("data")

    def statement(self, symbol: str, section: str) -> dict:
        """{"years": [...], "quarters": [...]} — rỗng nếu mã không có BCTC."""
        if section not in SECTIONS:
            raise ValueError(f"section không hợp lệ: {section}")
        data = self._data(f"company/{symbol}/financial-statement", section=section)
        if data is None:
            return {"years": [], "quarters": []}
        if not isinstance(data, dict):
            raise VciIqError(f"{symbol} {section}: dữ liệu lạ {str(data)[:200]}")
        return {"years": data.get("years") or [], "quarters": data.get("quarters") or []}

    def metrics(self, symbol: str) -> dict[str, list[dict]]:
        """{section: [{field, titleVi, titleEn, level, parent, ...}]} theo loại doanh nghiệp của mã."""
        data = self._data(f"company/{symbol}/financial-statement/metrics")
        return data if isinstance(data, dict) else {}

    def ratios(self, symbol: str) -> list[dict]:
        data = self._data(f"company/{symbol}/statistics-financial")
        return data if isinstance(data, list) else []

    def financials(self, symbol: str) -> dict | None:
        """Toàn bộ BCTC của một mã trong một lần; None nếu mã không có BCTC.

        Gọi báo cáo kết quả kinh doanh trước: nếu rỗng thì dừng, không tốn thêm request.
        """
        income = self.statement(symbol, "INCOME_STATEMENT")
        if not income["years"] and not income["quarters"]:
            return None
        statements = {"INCOME_STATEMENT": income}
        for section in SECTIONS:
            if section not in statements:
                statements[section] = self.statement(symbol, section)
        return {"statements": statements, "metrics": self.metrics(symbol), "ratios": self.ratios(symbol)}

    def events(
        self,
        symbol: str,
        codes: tuple[str, ...] = ("DIV", "ISS"),
        start: date = EVENTS_START,
        end: date | None = None,
    ) -> list[dict]:
        """Mọi sự kiện của một mã (đủ các trang). `codes`: DIV (cổ tức tiền), ISS (phát hành)..."""
        end = end or date(date.today().year + 2, 12, 31)
        out: list[dict] = []
        page = 0
        while True:
            data = self._data(
                "events",
                ticker=symbol,
                fromDate=start.strftime("%Y%m%d"),
                toDate=end.strftime("%Y%m%d"),
                eventCode=",".join(codes),
                page=str(page),
                size=str(EVENTS_PAGE_SIZE),
            )
            if not isinstance(data, dict):
                return out
            out += data.get("content") or []
            if data.get("last", True) or not data.get("content"):
                return out
            page += 1

    def event_detail(self, event_id: str) -> dict | None:
        data = self._data(f"events/{event_id}")
        return data if isinstance(data, dict) else None
