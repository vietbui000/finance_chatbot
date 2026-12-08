from datetime import date, datetime

import pandas as pd
import pytest

from core import paths
from core.calendar import TZ
from core.storage import LocalStorage
from pipelines import news_pdf as NP
from sources.pdf import PdfFetchError
from tests.pipelines.test_pdf_extractor import VN, FakeEngine, scan_pdf, text_pdf

NOW = datetime(2026, 12, 8, 17, 0, tzinfo=TZ)


def news_row(nid, *, ticker="FPT", pub="2026-11-01", group="important", ntype="insider_trade", url="auto"):
    return {
        "news_id": str(nid),
        "ticker": ticker,
        "title": f"tin {nid}",
        "published_at": pd.Timestamp(pub, tz=TZ),
        "pdf_url": f"https://cmsv5.fiingroup.vn/{nid}.pdf" if url == "auto" else url,
        "news_type": ntype,
        "news_group": group,
    }


def write_news(storage, rows):
    df = pd.DataFrame(rows)
    for t, part in df.groupby("ticker"):
        storage.write_parquet(paths.news_processed(t), part.reset_index(drop=True))


class FakeClient:
    def __init__(self, answers):
        self.answers = answers  # url → bytes | PdfFetchError
        self.calls = []

    def fetch(self, url):
        self.calls.append(url)
        a = self.answers[url]
        if isinstance(a, Exception):
            raise a
        return a

    def close(self): ...


@pytest.fixture
def storage(tmp_path):
    return LocalStorage(tmp_path / "data")


def url(nid):
    return f"https://cmsv5.fiingroup.vn/{nid}.pdf"


# ---------------------------------------------------------------- chọn tin


def test_candidates_filters_group_pdf_date_and_skipped_types():
    df = pd.DataFrame(
        [
            news_row(1),
            news_row(2, group="medium"),
            news_row(3, url=None),
            news_row(4, url="  "),
            news_row(5, pub="2023-01-01"),
            news_row(6, ntype="earnings"),
            news_row(7, ntype="dividend_cash"),
            news_row(8, ntype="dividend_stock"),
            news_row(9, ntype="issuance"),
        ]
    )
    assert NP.candidates(df, date(2023, 12, 8))["news_id"].tolist() == ["1", "9"]
    assert NP.candidates(df, date(2023, 12, 8), skip_types=())["news_id"].tolist() == ["1", "6", "7", "8", "9"]
    assert NP.candidates(pd.DataFrame(), date(2023, 1, 1)).empty


def test_pending_skips_final_results_and_exhausted_retries():
    cands = pd.DataFrame([news_row(i) for i in range(1, 6)])
    done = pd.DataFrame(
        {
            "news_id": ["1", "2", "3", "4"],
            "status": ["ok", "not_found", "fetch_error", "fetch_error"],
            "attempts": [1, 1, 1, NP.MAX_ATTEMPTS],
        }
    )
    assert NP.pending(cands, done)["news_id"].tolist() == ["3", "5"]


# ---------------------------------------------------------------- chạy hàng loạt


def test_run_extracts_records_errors_and_is_idempotent(storage):
    write_news(
        storage,
        [
            news_row(1, pub="2026-11-01"),
            news_row(2, pub="2026-11-02"),
            news_row(3, pub="2026-11-03"),
            news_row(4, pub="2026-11-04"),
            news_row(5, ticker="VNM", pub="2026-11-05"),
            news_row(6, ntype="earnings"),  # bị bỏ
        ],
    )
    client = FakeClient(
        {
            url(1): text_pdf([[VN, VN]]),
            url(2): scan_pdf(4),
            url(3): PdfFetchError("not_found", "HTTP 404"),
            url(4): b"%PDF-1.4 hong",
            url(5): PdfFetchError("fetch_error", "mất mạng"),
        }
    )
    rep = NP.run(storage=storage, client=client, engine=FakeEngine(text="x" * 300), workers=0, now=NOW)
    assert rep.candidates == 5 and rep.todo == 5
    assert dict(rep.statuses) == {"ok": 2, "not_found": 1, "bad_pdf": 1, "fetch_error": 1}
    assert client.calls[0] == url(5)  # mới nhất trước

    fpt = NP.load("FPT", storage).set_index("news_id")
    assert fpt.loc["1", "content_source"] == "pdf_text" and "Cổ phần" in fpt.loc["1", "text"]
    assert fpt.loc["2", "content_source"] == "pdf_ocr"
    assert (fpt.loc["2", "pages_total"], fpt.loc["2", "pages_read"], fpt.loc["2", "ocr_pages"]) == (4, 3, 3)
    assert fpt.loc["2", "engine"] == "fake" and fpt.loc["2", "extract_quality"] == pytest.approx(0.9)
    assert len(fpt.loc["1", "pdf_sha256"]) == 64
    assert fpt.loc["3", "status"] == "not_found" and fpt.loc["4", "status"] == "bad_pdf"
    assert (fpt["processed_at"] == pd.Timestamp(NOW)).all()
    assert NP.load("VNM", storage).loc[0, "status"] == "fetch_error"
    assert not storage.exists(paths.news_pdf("FPT", "1"))  # mặc định không lưu PDF gốc

    # chạy lại: chỉ thử lại lỗi tạm thời
    client.calls.clear()
    client.answers[url(5)] = scan_pdf(1)
    rep2 = NP.run(storage=storage, client=client, engine=FakeEngine(), workers=0, now=NOW)
    assert client.calls == [url(5)]
    assert dict(rep2.statuses) == {"ok": 1}
    vnm = NP.load("VNM", storage).iloc[0]
    assert (vnm["status"], vnm["attempts"]) == ("ok", 2)
    assert len(NP.load("FPT", storage)) == 4

    client.calls.clear()
    assert NP.run(storage=storage, client=client, workers=0, now=NOW).todo == 0
    assert client.calls == []


def test_retryable_errors_stop_after_max_attempts(storage):
    write_news(storage, [news_row(1)])
    client = FakeClient({url(1): PdfFetchError("fetch_error", "mất mạng")})
    for _ in range(NP.MAX_ATTEMPTS + 2):
        NP.run(storage=storage, client=client, workers=0, now=NOW)
    assert len(client.calls) == NP.MAX_ATTEMPTS
    assert NP.load("FPT", storage).loc[0, "attempts"] == NP.MAX_ATTEMPTS


def test_extract_error_is_retryable(storage):
    class Broken:
        name = "broken"

        def ocr(self, image):
            raise OSError("tesseract is not installed")

    write_news(storage, [news_row(1)])
    client = FakeClient({url(1): scan_pdf(1)})
    rep = NP.run(storage=storage, client=client, engine=Broken(), workers=0, now=NOW)
    assert dict(rep.statuses) == {"extract_error": 1}
    assert "tesseract" in NP.load("FPT", storage).loc[0, "error"]
    rep = NP.run(storage=storage, client=client, engine=FakeEngine(), workers=0, now=NOW)
    assert dict(rep.statuses) == {"ok": 1}


def test_limit_since_ticker_and_keep_pdf(storage):
    write_news(storage, [news_row(i, pub=f"2026-11-0{i}") for i in range(1, 5)] + [news_row(9, ticker="VNM")])
    client = FakeClient({url(i): scan_pdf(1) for i in (1, 2, 3, 4, 9)})
    rep = NP.run(
        ["fpt"],
        since=date(2026, 11, 2),
        limit=2,
        keep_pdf=True,
        storage=storage,
        client=client,
        engine=FakeEngine(),
        workers=0,
        now=NOW,
    )
    assert rep.tickers == 1 and rep.candidates == 3 and rep.todo == 2
    assert client.calls == [url(4), url(3)]
    assert storage.read_bytes(paths.news_pdf("FPT", "4")) == client.answers[url(4)]
    assert not storage.exists(paths.news_pdf_processed("VNM"))


def test_default_since_is_three_years_back(storage):
    write_news(storage, [news_row(1, pub="2023-12-09"), news_row(2, pub="2023-12-07")])
    client = FakeClient({url(1): scan_pdf(1), url(2): scan_pdf(1)})
    NP.run(storage=storage, client=client, engine=FakeEngine(), workers=0, now=NOW)
    assert client.calls == [url(1)]


def test_no_news_no_work(storage):
    rep = NP.run(storage=storage, client=FakeClient({}), workers=0, now=NOW)
    assert rep.todo == 0 and rep.tickers == 0


def test_process_one_for_in_session_use(storage):
    client = FakeClient({url(1): scan_pdf(2)})
    rec = NP.process_one(
        {"news_id": "1", "ticker": "FPT", "pdf_url": url(1)},
        client=client,
        engine=FakeEngine(),
        storage=storage,
        now=NOW,
    )
    assert rec["status"] == "ok" and rec["content_source"] == "pdf_ocr" and rec["ocr_pages"] == 2
    bad = NP.process_one(
        {"news_id": "2", "ticker": "FPT", "pdf_url": "x"},
        client=FakeClient({"x": PdfFetchError("http_error", "URL không hợp lệ")}),
        storage=storage,
    )
    assert bad["status"] == "http_error" and "processed_at" in bad


def test_stats_counts_statuses(storage):
    write_news(storage, [news_row(1), news_row(2)])
    client = FakeClient({url(1): scan_pdf(1), url(2): PdfFetchError("not_found", "404")})
    NP.run(storage=storage, client=client, engine=FakeEngine(), workers=0, now=NOW)
    s = NP.stats(storage).set_index("status")["n"]
    assert s["ok"] == 1 and s["not_found"] == 1


def test_process_pool_path_runs_real_subprocesses(storage, monkeypatch):
    """workers > 0: OCR qua ProcessPoolExecutor thật (dùng PDF có lớp chữ để không cần Tesseract)."""
    write_news(storage, [news_row(1), news_row(2)])
    client = FakeClient({url(1): text_pdf([[VN, VN]]), url(2): text_pdf([[VN, VN]])})
    rep = NP.run(storage=storage, client=client, workers=2, now=NOW)
    assert dict(rep.statuses) == {"ok": 2}
    assert set(NP.load("FPT", storage)["content_source"]) == {"pdf_text"}
