import httpx
import pytest

from sources.vci_iq import BASE_URL, VciIqClient, VciIqError


def _ok(data):
    return httpx.Response(200, json={"status": 200, "successful": True, "data": data})


def _client(handler):
    http = httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(handler))
    return VciIqClient(http, min_interval=0)


def test_financials_fetches_all_sections_metrics_and_ratios():
    seen = []

    def handler(req):
        seen.append((req.url.path, req.url.params.get("section")))
        if req.url.path.endswith("financial-statement"):
            return _ok({"years": [{"yearReport": 2025, "lengthReport": 5}], "quarters": []})
        if req.url.path.endswith("metrics"):
            return _ok({"INCOME_STATEMENT": [{"field": "isa3"}]})
        return _ok([{"year": "2025", "quarter": 5, "roe": 0.2}])

    out = _client(handler).financials("FPT")
    assert set(out["statements"]) == {"INCOME_STATEMENT", "BALANCE_SHEET", "CASH_FLOW", "NOTE"}
    assert out["metrics"] == {"INCOME_STATEMENT": [{"field": "isa3"}]}
    assert out["ratios"][0]["roe"] == 0.2
    assert seen[0] == ("/api/iq-insight-service/v1/company/FPT/financial-statement", "INCOME_STATEMENT")
    assert len(seen) == 6


@pytest.mark.parametrize("data", [None, {"years": [], "quarters": []}])
def test_financials_none_when_symbol_has_no_statements(data):
    calls = []

    def handler(req):
        calls.append(req)
        return _ok(data)

    assert _client(handler).financials("E1VFVN30") is None
    assert len(calls) == 1  # dừng ngay, không gọi thêm


def test_unsuccessful_envelope_raises():
    def handler(req):
        return httpx.Response(200, json={"successful": False, "msg": "error"})

    with pytest.raises(VciIqError):
        _client(handler).statement("FPT", "BALANCE_SHEET")


def test_rejects_unknown_section():
    with pytest.raises(ValueError):
        _client(lambda r: _ok(None)).statement("FPT", "FOO")
