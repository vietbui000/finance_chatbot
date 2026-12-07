import pytest

from bot import glossary, wording
from bot.handlers import giaithich


def test_at_least_40_unique_terms():
    assert len(glossary.TERMS) >= 40  # tiêu chí GĐ2
    keys = [t.key for t in glossary.TERMS]
    assert len(keys) == len(set(keys))


def test_terms_have_no_forbidden_words():
    for t in glossary.TERMS:
        assert wording.check(t.text) == [], t.key
        assert len(giaithich.term_text(t)) < 1000


@pytest.mark.parametrize(
    ("query", "key"),
    [
        ("P/E", "pe"),
        ("pe", "pe"),
        ("p/e là gì", "pe"),
        ("giá trần", "tran"),
        ("GIA TRAN", "tran"),
        ("RSI", "rsi"),
        ("ma50", "ma"),
        ("T+2", "t2"),
        ("nợ xấu", "noxau"),
        ("vn-index", "vnindex"),
        ("đường trung bình", "ma"),
    ],
)
def test_lookup(query, key):
    assert glossary.lookup(query).key == key


def test_suggest_for_typos():
    assert glossary.lookup("bolinger") is None
    assert glossary.suggest("bolinger")[0].key == "bollinger"
    assert "Có phải bạn muốn" in giaithich.not_found_text("roee")
    assert "danh sách" in giaithich.not_found_text("xyzxyz")


def test_normalize():
    assert glossary.normalize("Đường  Trung-bình") == "duongtrungbinh"
    assert glossary.normalize("P/E") == "pe"


def test_list_text_contains_all_titles():
    text = giaithich.list_text()
    assert all(t.title in text for t in glossary.TERMS)
    assert len(text) <= 4096


def test_button_skips_unknown_keys_and_fits_callback_limit():
    assert giaithich.explain_button(["khongco"]) is None
    keys = [t.key for t in glossary.TERMS]  # quá nhiều → bị cắt cho vừa 64 byte
    data = giaithich.explain_button(keys).inline_keyboard[0][0].callback_data
    assert len(data.encode()) <= 64


def test_terms_text():
    text = giaithich.terms_text(["roe", "pe", "khongco"])
    assert "ROE" in text and "P/E" in text
    assert len(giaithich.terms_text([t.key for t in glossary.TERMS])) <= 4096
