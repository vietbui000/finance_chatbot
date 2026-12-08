from datetime import date, datetime

import pandas as pd
import pytest

from core import paths
from core.calendar import TZ
from core.storage import LocalStorage
from pipelines import credibility as C
from pipelines import news_item as NI
from pipelines import news_pdf as NP
from sources.pdf import PdfFetchError
from tests.pipelines.test_news_pdf import FakeClient, news_row
from tests.pipelines.test_pdf_extractor import FakeEngine, scan_pdf

NOW = datetime(2026, 12, 8, 17, 0, tzinfo=TZ)
PDF = "https://cmsv6.fiingroup.vn/medialib/FPT/1.pdf"
FPT_TEXT = "CÔNG TY CỔ PHẦN FPT. Nghị quyết Hội đồng quản trị về việc ký hợp đồng với đối tác. " * 4
OTHER_TEXT = "CÔNG TY CỔ PHẦN SỮA VIỆT NAM. Nghị quyết Hội đồng quản trị về việc ký hợp đồng. " * 4
NAMES = ("Công ty Cổ phần FPT", "FPT Corp")


def ssi(nid=1, source="HOSE", link="https://www.hsx.vn/x", pdf=PDF, title="FPT: Nghị quyết HĐQT về hợp đồng lớn"):
    body = f'<p>Nội dung</p><a href="{pdf}">tải</a>' if pdf else "<p>Nội dung</p>"
    return {
        "newId": nid,
        "symbol": "FPT",
        "title": title,
        "fullContent": body,
        "newsSource": source,
        "sourceCode": (source or "").lower(),
        "newsSourceLink": link,
        "categoryCode": "instr",
        "publicDate": "05/12/2026 17:26:00",
        "updateDate": "05/12/2026 17:26:00",
    }


@pytest.fixture
def storage(tmp_path):
    return LocalStorage(tmp_path / "data")


def row(**kw):
    r = NI.from_ssi(ssi(**kw), "FPT", NOW)
    assert r is not None
    return r


def test_from_ssi_builds_classified_row():
    r = row()
    assert r["news_id"] == "1" and r["ticker"] == "FPT" and r["pdf_url"] == PDF
    assert r["news_group"] == "important" and r["published_at"] == pd.Timestamp("2026-12-05 17:26", tz=TZ)
    assert NI.from_ssi({**ssi(), "publicDate": None}, "FPT") is None


def test_official_news_has_final_tier_before_pdf():
    it = NI.prepare(row())
    assert it.tier == C.OFFICIAL and it.needs_pdf and it.final  # cảnh báo được ngay, OCR sau
    assert it.pdf_row == {"news_id": "1", "ticker": "FPT", "pdf_url": PDF}


def test_press_with_pdf_becomes_verified_after_ocr():
    r = row(source="CafeF", link="https://cafef.vn/a")
    it = NI.prepare(r, names=NAMES)
    assert it.tier == C.UNVERIFIED and it.needs_pdf and not it.final
    assert "PDF chưa được đọc" in it.credibility.reason
    client = FakeClient({PDF: scan_pdf(1)})
    done = NI.handle(r, client=client, engine=FakeEngine(text=FPT_TEXT), names=NAMES, now=NOW)
    assert done.tier == C.VERIFIED and done.final and done.credibility.doc_match is True
    assert done.pdf["status"] == "ok" and done.pdf_new and client.calls == [PDF]
    wrong = NI.handle(r, client=FakeClient({PDF: scan_pdf(1)}), engine=FakeEngine(text=OTHER_TEXT), names=NAMES)
    assert wrong.tier == C.UNVERIFIED and wrong.credibility.doc_match is False


def test_no_pdf_needed_for_unimportant_skipped_or_pdfless_news():
    assert not NI.prepare(row(title="FPT: Thông báo ký hợp đồng kiểm toán BCTC 2026")).needs_pdf  # hành chính
    assert not NI.prepare(row(title="FPT: Báo cáo tài chính quý 3/2026")).needs_pdf  # KQKD: số liệu đã có từ BCTC
    it = NI.prepare(row(source="CafeF", link="https://cafef.vn/a", pdf=None))
    assert not it.needs_pdf and it.final and "không có PDF" in it.credibility.reason
    # handle không gọi mạng khi không cần PDF
    assert NI.handle(row(pdf=None), client=FakeClient({})).tier == C.OFFICIAL


def test_prepare_accepts_rows_from_other_sources_and_validates():
    it = NI.prepare(
        {
            "news_id": 77,
            "ticker": "fpt",
            "title": "FPT: Nghị quyết HĐQT về hợp đồng lớn",
            "source": "HOSE",
            "url": "https://www.hsx.vn/y",
            "pdf_url": None,
            "published_at": pd.Timestamp("2026-12-08 09:00", tz=TZ),
        }
    )
    assert it.news_id == "77" and it.ticker == "FPT" and it.row["news_group"] == "important"
    with pytest.raises(ValueError):
        NI.prepare({"ticker": "FPT", "title": "x"})


def test_complete_rejects_result_of_another_news():
    it = NI.prepare(row())
    with pytest.raises(ValueError):
        NI.complete(it, {"news_id": "2", "status": "ok"})


def test_transient_pdf_error_keeps_needing_pdf():
    r = row(source="CafeF", link="https://cafef.vn/a")
    it = NI.handle(r, client=FakeClient({PDF: PdfFetchError("fetch_error", "timeout")}))
    assert it.needs_pdf and not it.final and it.pdf["status"] == "fetch_error"


def test_save_is_idempotent_and_reuses_stored_pdf(storage):
    r = row(source="CafeF", link="https://cafef.vn/a")
    it = NI.handle(r, client=FakeClient({PDF: scan_pdf(1)}), engine=FakeEngine(text=FPT_TEXT), names=NAMES, now=NOW)
    assert NI.save([it], storage) == 1
    assert NI.save([it], storage) == 0  # ghi lại cùng tin: không trùng
    news = storage.read_parquet(paths.news_processed("FPT"))
    assert news["news_id"].tolist() == ["1"] and str(news["published_at"].dtype) == f"datetime64[ns, {TZ.key}]"
    pdf = NP.load("FPT", storage)
    assert pdf["news_id"].tolist() == ["1"] and pdf["attempts"].tolist() == [
        1
    ]  # ghi lại cùng kết quả không tính thêm lần thử
    # Lần sau (vd. tin được SSI gửi lại): dùng kết quả PDF đã có, không tải lại
    client = FakeClient({})
    again = NI.handle(r, client=client, names=NAMES, storage=storage)
    assert client.calls == [] and again.tier == C.VERIFIED and not again.pdf_new
    assert NI.save([again], storage) == 0 and NP.load("FPT", storage)["attempts"].tolist() == [1]


def test_stored_transient_error_is_retried_until_max_attempts(storage):
    r = row(source="CafeF", link="https://cafef.vn/a")
    for k in range(1, NP.MAX_ATTEMPTS + 1):
        it = NI.prepare(r, storage=storage)
        assert it.needs_pdf, k
        NI.save([NI.handle(r, client=FakeClient({PDF: PdfFetchError("fetch_error", "x")}), storage=storage)], storage)
    assert not NI.prepare(r, storage=storage).needs_pdf  # đã thử đủ số lần


def test_save_merges_with_existing_news_and_new_types(storage):
    NI.save([NI.prepare(row(nid=1)), NI.prepare(row(nid=2, title="FPT: Thông báo thay đổi nhân sự"))], storage)
    naive = {**row(nid=3), "published_at": datetime(2026, 12, 8, 9, 0), "updated_at": None, "received_at": None}
    assert NI.save([NI.prepare(naive)], storage) == 1  # giờ không múi giờ → coi là giờ Việt Nam
    news = storage.read_parquet(paths.news_processed("FPT"))
    assert news["news_id"].tolist() == ["1", "2", "3"]
    assert news.loc[2, "published_at"] == pd.Timestamp("2026-12-08 09:00", tz=TZ)
    assert NI.save([], storage) == 0


def test_wants_pdf_matches_batch_candidates():
    rows = [
        news_row(1),
        news_row(2, group="medium"),
        news_row(3, url=None),
        news_row(4, url="  "),
        news_row(5, pub="2023-01-01"),
        news_row(6, ntype="earnings"),
        news_row(9, ntype="issuance"),
    ]
    since = date(2023, 12, 8)
    batch = NP.candidates(pd.DataFrame(rows), since)["news_id"].tolist()
    assert [r["news_id"] for r in rows if NP.wants_pdf(r, since)] == batch
