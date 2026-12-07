from datetime import date, datetime

import httpx
import pytest

from sources.ssi_news import SsiError, SsiNewsClient


def _client(handler):
    return SsiNewsClient(httpx.Client(transport=httpx.MockTransport(handler)), min_interval=0)


def test_splits_into_180_day_windows_and_pages():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        p = req.url.params
        calls.append((p["fromDate"], p["toDate"], p["page"]))
        a = datetime.strptime(p["fromDate"], "%d/%m/%Y").date()
        total = 150 if a == date(2025, 1, 1) else 3  # cửa sổ đầu có 2 trang
        page = int(p["page"])
        n = min(100, total - (page - 1) * 100)
        data = [{"newId": f"{a}-{page}-{i}"} for i in range(max(n, 0))]
        return httpx.Response(200, json={"data": data, "paging": {"total": total, "page": page, "pageSize": 100}})

    items = _client(handler).company_news("FPT", date(2025, 1, 1), date(2025, 12, 31))
    assert len(items) == 150 + 3 + 3
    windows = sorted({(a, b) for a, b, _ in calls})
    assert windows[0] == ("01/01/2025", "29/06/2025")  # 180 ngày tính cả hai đầu
    assert all(int(p) <= 2 for *_, p in calls)


def test_bad_request_raises_instead_of_silently_stopping():
    def handler(req):
        return httpx.Response(400, json={"message": "Hệ thống xảy ra lỗi"})

    with pytest.raises(SsiError):
        _client(handler).company_news("FPT", date(2025, 1, 1), date(2025, 1, 31))


def test_window_without_news_returns_empty_not_error():
    def handler(req):
        return httpx.Response(200, json={"code": "SUCCESS", "data": None, "paging": {"total": 0, "page": 1}})

    assert _client(handler).company_news("MZG", date(2025, 1, 1), date(2025, 12, 31)) == []


def test_unexpected_payload_still_raises():
    def handler(req):
        return httpx.Response(200, json={"data": "oops"})

    with pytest.raises(SsiError):
        _client(handler).company_news("FPT", date(2025, 1, 1), date(2025, 1, 31))
