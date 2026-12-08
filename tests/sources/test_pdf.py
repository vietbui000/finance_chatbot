import httpx
import pytest

from sources import pdf as P

PDF = b"%PDF-1.4\n...noi dung..."


def client(handler, **kw):
    return P.PdfClient(httpx.Client(transport=httpx.MockTransport(handler)), min_interval=0, **kw)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(P.time, "sleep", lambda s: None)


def test_fetch_returns_pdf_bytes():
    with client(lambda req: httpx.Response(200, content=PDF)) as c:
        assert c.fetch("https://cmsv5.fiingroup.vn/a.pdf") == PDF


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (httpx.Response(404), "not_found"),
        (httpx.Response(410), "not_found"),
        (httpx.Response(403), "http_error"),
        (httpx.Response(200, content=b"<html>loi</html>"), "not_pdf"),
        (httpx.Response(200, content=PDF, headers={"content-length": "999999999"}), "too_large"),
    ],
)
def test_permanent_errors_are_not_retried(response, kind):
    calls = []

    def handler(req):
        calls.append(req)
        return response

    with client(handler) as c, pytest.raises(P.PdfFetchError) as e:
        c.fetch("https://x.vn/a.pdf")
    assert e.value.kind == kind and not e.value.retryable
    assert len(calls) == 1


def test_body_larger_than_limit_without_header():
    with client(lambda req: httpx.Response(200, content=PDF + b"x" * 100), max_bytes=50) as c:
        with pytest.raises(P.PdfFetchError, match="> 5e-05 MB|MB") as e:
            c.fetch("https://x.vn/a.pdf")
    assert e.value.kind == "too_large"


def test_server_errors_are_retried_then_succeed():
    answers = iter([httpx.Response(503), httpx.Response(429), httpx.Response(200, content=PDF)])
    with client(lambda req: next(answers)) as c:
        assert c.fetch("https://x.vn/a.pdf") == PDF


def test_network_errors_exhaust_retries_as_retryable():
    calls = []

    def handler(req):
        calls.append(req)
        raise httpx.ConnectError("mất mạng")

    with client(handler, max_retries=3) as c, pytest.raises(P.PdfFetchError) as e:
        c.fetch("https://x.vn/a.pdf")
    assert e.value.kind == "fetch_error" and e.value.retryable
    assert len(calls) == 3


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://x.vn/a.pdf", "khong-phai-url"])
def test_rejects_non_http_urls(url):
    with client(lambda req: httpx.Response(200, content=PDF)) as c, pytest.raises(P.PdfFetchError) as e:
        c.fetch(url)
    assert e.value.kind == "http_error"


def test_rate_limit_is_per_host(monkeypatch):
    clock = {"t": 100.0}
    waits = []
    monkeypatch.setattr(P.time, "monotonic", lambda: clock["t"])

    def sleep(s):
        waits.append(round(s, 3))
        clock["t"] += s

    monkeypatch.setattr(P.time, "sleep", sleep)
    c = P.PdfClient(httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=PDF))))
    c.fetch("https://a.vn/1.pdf")
    c.fetch("https://b.vn/1.pdf")  # máy chủ khác: không chờ
    c.fetch("https://a.vn/2.pdf")  # cùng máy chủ: chờ đủ 0,5 s
    assert waits == [0.5]
