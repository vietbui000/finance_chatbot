import json
from datetime import date, datetime

import httpx
import pytest

from core.calendar import TZ
from sources.vci import BASE_URL, VciClient, VciError, parse_ohlcv


def _ts(y, m, d):
    return int(datetime(y, m, d, tzinfo=TZ).timestamp())


def _bar(symbol, days, close=100.0):
    n = len(days)
    return {
        "symbol": symbol,
        "t": [str(_ts(*d)) for d in days],
        "o": [close] * n,
        "h": [close + 1] * n,
        "l": [close - 1] * n,
        "c": [close] * n,
        "v": [1000] * n,
        "accumulatedValue": [5.0] * n,
    }


def _client(handler, **kw):
    http = httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(handler))
    return VciClient(http, min_interval=0, **kw)


def test_parse_ohlcv_long_format_with_vn_dates():
    df = parse_ohlcv([_bar("FPT", [(2026, 12, 1), (2026, 12, 2)]), _bar("VCB", [(2026, 12, 2)])])
    assert list(df.columns) == ["symbol", "date", "open", "high", "low", "close", "volume", "value"]
    assert len(df) == 3
    assert df.loc[df.symbol == "FPT", "date"].dt.date.tolist() == [date(2026, 12, 1), date(2026, 12, 2)]


def test_parse_skips_symbols_without_bars():
    df = parse_ohlcv([{"symbol": "XXX", "t": []}])
    assert df.empty


def test_parse_rejects_error_payload():
    with pytest.raises(VciError):
        parse_ohlcv({"error": True})


def test_ohlcv_batches_symbols_and_sends_range():
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append(body)
        return httpx.Response(200, json=[_bar(s, [(2026, 12, 1)]) for s in body["symbols"]])

    c = _client(handler, batch_size=2)
    df = c.ohlcv(["A01", "A02", "A03"], date(2026, 11, 1), date(2026, 12, 1))
    assert [b["symbols"] for b in seen] == [["A01", "A02"], ["A03"]]
    assert seen[0]["timeFrame"] == "ONE_DAY"
    assert seen[0]["from"] == _ts(2026, 11, 1) and seen[0]["to"] == _ts(2026, 12, 2)
    assert sorted(df.symbol) == ["A01", "A02", "A03"]


def test_retries_on_server_error(monkeypatch):
    monkeypatch.setattr("sources.http.time.sleep", lambda s: None)
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, text="busy")
        return httpx.Response(200, json=[{"symbol": "FPT"}, {"symbol": "ACB"}])

    assert _client(handler).group("VN30") == ["ACB", "FPT"]
    assert calls["n"] == 3


def test_client_error_is_not_retried(monkeypatch):
    monkeypatch.setattr("sources.http.time.sleep", lambda s: None)
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(400, json={"message": "Invalid params"})

    with pytest.raises(VciError, match="400"):
        _client(handler).group("VN30")
    assert calls["n"] == 1


def test_all_symbols_includes_delisted_and_renames_columns():
    rows = [
        {
            "symbol": "FPT",
            "type": "STOCK",
            "board": "HSX",
            "organName": "FPT",
            "organShortName": "FPT",
            "icbCode2": "9500",
        },
        {"symbol": "ROS", "type": "STOCK", "board": "DELISTED", "organName": "FLC Faros", "organShortName": None},
        {"symbol": "CFPT2601", "type": "CW", "board": "HSX", "organName": "CW"},
    ]

    def handler(req):
        assert req.url.path.endswith("price/symbols/getAll")
        return httpx.Response(200, json=rows)

    df = _client(handler).all_symbols()
    assert list(df.columns) == ["symbol", "type", "board", "name", "short_name", "icb_code2"]
    assert df.set_index("symbol").loc["ROS", "board"] == "DELISTED"
