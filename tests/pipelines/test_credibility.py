import pandas as pd
import pytest

from core import paths
from core.storage import LocalStorage
from pipelines import credibility as C

HOSE_URL = "https://www.hsx.vn/Modules/Cms/Web/NewsDetail/abc"
HNX_URL = "https://hnx.vn/thong-tin-cong-bo-ny-hnx/abc.html"
PDF_OK = {
    "status": "ok",
    "content_source": "pdf_ocr",
    "extract_quality": 0.88,
    "text": "CÔNG TY CỔ PHẦN FPT\nNghị quyết",
}
FPT_NAMES = ("Công ty Cổ phần FPT", "FPT Corp")


def test_config_loads():
    cfg = C.load()
    assert "hsx.vn" in cfg.channels["HOSE"] and "hnx.vn" in cfg.channels["HNX"]
    assert 0 < cfg.min_quality < 1 and "cong" in cfg.generic_words


def test_parse_rejects_channel_without_domain():
    with pytest.raises(ValueError):
        C.parse({"official_channels": {"HOSE": []}})


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://www.hsx.vn/a", "www.hsx.vn"),
        ("HTTP://HNX.VN:443/x", "hnx.vn"),
        (None, None),
        ("", None),
        ("abc", None),
    ],
)
def test_domain(url, host):
    assert C.domain(url) == host


def test_official_needs_source_and_url_domain():
    a = C.assess("HOSE", HOSE_URL, "FPT")
    assert a.tier == C.OFFICIAL and a.badge == "✅" and "www.hsx.vn" in a.reason
    assert C.assess("HNX", "https://owa.hnx.vn/x", "SHS").tier == C.OFFICIAL  # tên miền con
    assert C.assess("hnx ", HNX_URL, "SHS").tier == C.OFFICIAL  # tên nguồn không phân biệt hoa/thường
    # Ghi HOSE nhưng link không thuộc sở, hoặc domain chỉ "giống" hsx.vn
    for url in ("https://cafef.vn/a", "https://fakehsx.vn/a", "https://hsx.vn.evil.com/a", None):
        a = C.assess("HOSE", url, "FPT")
        assert a.tier == C.UNVERIFIED and "Nguồn ghi HOSE" in a.reason
    # Link sở nhưng nguồn là báo chí: không chính thức
    assert C.assess("CafeF", HOSE_URL, "FPT").tier == C.UNVERIFIED


def test_official_does_not_wait_for_pdf_but_keeps_doc_match():
    a = C.assess("HOSE", HOSE_URL, "FPT", None, has_pdf=True)
    assert a.tier == C.OFFICIAL and a.doc_match is None
    wrong = PDF_OK | {"text": "CÔNG TY CỔ PHẦN SỮA VIỆT NAM"}
    a = C.assess("HOSE", HOSE_URL, "FPT", wrong, FPT_NAMES)
    assert a.tier == C.OFFICIAL and a.doc_match is False  # PDF đính nhầm vẫn bị đánh dấu


def test_verified_needs_readable_matching_pdf():
    a = C.assess("CafeF", "https://cafef.vn/a", "FPT", PDF_OK, FPT_NAMES)
    assert a.tier == C.VERIFIED and a.badge == "🟢" and a.doc_match is True
    cases = {
        "PDF không đọc được (not_found)": PDF_OK | {"status": "not_found"},
        "PDF không có nội dung chữ": PDF_OK | {"content_source": "pdf_empty"},
        "chất lượng thấp": PDF_OK | {"extract_quality": 0.3},
        "không nhắc tới FPT": PDF_OK | {"text": "Công ty Cổ phần Sữa Việt Nam"},
    }
    for reason, pdf in cases.items():
        a = C.assess("CafeF", "https://cafef.vn/a", "FPT", pdf, FPT_NAMES)
        assert a.tier == C.UNVERIFIED and reason in a.reason, a


def test_unverified_reasons():
    assert "không có PDF" in C.assess("CafeF", "https://cafef.vn/a", "FPT", has_pdf=False).reason
    assert "chưa được đọc" in C.assess("CafeF", "https://cafef.vn/a", "FPT", has_pdf=True).reason
    assert "tự sinh" in C.assess(None, None, "FPT").reason
    assert C.assess(float("nan"), None, "FPT").tier == C.UNVERIFIED


@pytest.mark.parametrize(
    ("text", "ticker", "names", "ok"),
    [
        (
            "Ngân hàng TMCP Đầu tư và Phát triển Việt Nam",
            "BID",
            ("Ngân hàng TMCP Đầu tư và Phát triển Việt Nam",),
            True,
        ),
        # OCR mất/sai dấu vẫn khớp vì so khớp sau khi bỏ dấu
        ("CÔNG TY CỎ PHÀN CHỨNG KHOÁN THÀNH CÔNG", "TCI", ("Công ty Cổ phần Chứng khoán Thành Công",), True),
        ("Mã chứng khoán: TCI.", "TCI", (), True),
        ("XTCI không phải mã", "TCI", (), False),  # khớp nguyên từ
        # Tên chỉ còn từ chung / số → không dùng, tránh khớp nhầm "32" ở công ty khác
        ("Công ty cổ phần ABC, 32 Lê Lợi", "A32", ("Công ty Cổ phần 32",), False),
        ("", "FPT", FPT_NAMES, False),
        (None, "FPT", FPT_NAMES, False),
    ],
)
def test_document_matches(text, ticker, names, ok):
    assert C.document_matches(text, ticker, names) is ok


def test_name_words():
    assert C.name_words("Công ty Cổ phần Chứng khoán Thành Công") == ("chung", "khoan", "thanh")
    assert C.name_words("Công ty Cổ phần 32") == ()
    assert C.name_words("Công ty Cổ phần Miza") == ("miza",)
    assert C.name_words("Công ty Cổ phần ABC") == ()  # một từ ngắn


def _news() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "news_id": ["1", "2", "3", "4"],
            "ticker": ["FPT"] * 4,
            "source": ["HOSE", "CafeF", "CafeF", None],
            "url": [HOSE_URL, "https://cafef.vn/a", "https://cafef.vn/b", None],
            "pdf_url": ["https://cmsv5.fiingroup.vn/a.pdf", "https://cafefcdn.com/b.pdf", None, None],
        }
    )


def test_annotate_joins_pdf_results_by_news_id():
    pdf = pd.DataFrame([PDF_OK | {"news_id": "2"}, PDF_OK | {"news_id": "1", "text": "Sữa Việt Nam"}])
    out = C.annotate(_news(), pdf, {"FPT": FPT_NAMES})
    assert out["tier"].tolist() == [C.OFFICIAL, C.VERIFIED, C.UNVERIFIED, C.UNVERIFIED]
    assert out["doc_match"].tolist() == [False, True, None, None]
    assert "không có PDF" in out.loc[2, "tier_reason"] and "tự sinh" in out.loc[3, "tier_reason"]
    assert C.annotate(_news())["tier"].tolist() == [C.OFFICIAL] + [C.UNVERIFIED] * 3  # chưa có bảng PDF


def test_annotate_all_and_sample(tmp_path):
    st = LocalStorage(tmp_path)
    news = _news().assign(
        title=["a", "b", "c", ""],
        published_at=pd.date_range("2026-01-01", periods=4, tz="Asia/Ho_Chi_Minh"),
        news_type="other",
        news_group=["important", "medium", "medium", "auto"],
    )
    st.write_parquet(paths.news_processed("FPT"), news)
    st.write_parquet(paths.news_pdf_processed("FPT"), pd.DataFrame([PDF_OK | {"news_id": "2"}]))
    st.write_parquet(
        paths.SYMBOLS, pd.DataFrame({"symbol": ["FPT"], "name": [FPT_NAMES[0]], "short_name": [FPT_NAMES[1]]})
    )
    df = C.annotate_all(storage=st)
    assert df["tier"].value_counts().to_dict() == {C.UNVERIFIED: 2, C.OFFICIAL: 1, C.VERIFIED: 1}
    assert df.loc[df["news_id"] == "2", "pdf_text_head"].iloc[0].startswith("CÔNG TY CỔ PHẦN FPT")
    assert "4 tin, 1 mã" in C.summarize(df)
    s = C.sample(df, n=6)
    assert len(s) == 3 and "" not in s["title"].tolist() and {"dung_tier", "ghi_chu"} <= set(s.columns)
