from datetime import date

import pandas as pd

from bot import charts, wording
from bot import formatting as f
from bot.handlers import gia, start
from bot.services import market


def _snap(**kw) -> market.PriceSnapshot:
    base = dict(
        ticker="FPT",
        sector="Công nghệ",
        date=date(2026, 12, 4),
        open=95_000,
        high=97_000,
        low=94_800,
        close=96_500,
        prev_close=95_300,
        volume=2_350_000,
        value=226.8e9,
        avg_volume_20=1_900_000,
        high_52w=120_300,
        low_52w=80_100,
        sessions=4000,
    )
    return market.PriceSnapshot(**(base | kw))


def test_formatting():
    assert f.price(96500) == "96.500"
    assert f.pct(1.2591) == "+1,26%"
    assert f.pct(-0.5) == "-0,50%"
    assert f.signed(0) == "0"
    assert f.volume(2_350_000) == "2,35 triệu cp"
    assert f.volume(850_000) == "850.000 cp"
    assert f.money(226.8e9) == "227 tỷ đồng"
    assert f.money(12.34e9) == "12,3 tỷ đồng"
    assert f.money(1.5e12) == "1,50 nghìn tỷ đồng"
    assert f.money(850e6) == "850 triệu đồng"
    assert f.day(date(2026, 1, 5)) == "05/01/2026"


def test_wording_check():
    assert wording.check("Bạn NÊN MUA ngay") == ["nên mua"]
    assert wording.check("Giá tăng 2%") == []


def test_price_text():
    text = gia.price_text(_snap())
    assert "<b>96.500 đ</b>" in text
    assert "+1.200 đ (+1,26%)" in text
    assert "1,2 lần trung bình 20 phiên" in text
    assert "52 tuần" in text
    assert len(text) < 1024  # giới hạn chú thích ảnh của Telegram


def test_price_text_new_listing():
    text = gia.price_text(_snap(prev_close=None, avg_volume_20=None, sessions=12))
    assert "so với phiên trước" not in text
    assert "12 phiên đã niêm yết" in text


def test_not_found_text_escapes_input():
    r = market.Resolved(None, False, ["FPT"])
    text = gia.not_found_text("<x>", r)
    assert "&lt;X&gt;" in text and "/gia FPT" in text


def test_no_forbidden_words_in_messages():
    for text in (start.START_TEXT, start.HELP_TEXT, gia.price_text(_snap()), gia.USAGE):
        assert wording.check(text) == []


def test_candles_png():
    dates = pd.bdate_range("2026-01-01", periods=80)
    df = pd.DataFrame(
        {"date": dates, "open": 100.0, "high": 110.0, "low": 90.0, "close": 105.0, "volume": 1000.0, "value": 1.0}
    )
    png = charts.candles(df, "FPT — 3 tháng gần nhất")
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def test_news_text_escapes_and_links():
    from datetime import datetime

    from bot.handlers import tin
    from bot.services.news import NewsItem

    items = [
        NewsItem(
            datetime(2026, 12, 5, 17, 26),
            "HOSE",
            "FPT: <Nghị quyết> & cổ tức",
            "https://hsx.vn/a?x=1&y=2",
            "https://f/a.pdf",
            "official",
        ),
        NewsItem(datetime(2026, 12, 4, 9, 0), "CafeF", "Bài báo", None, None),
        NewsItem(datetime(2026, 12, 3, 9, 0), "CafeF", "Bài có PDF", None, "https://c/b.pdf", "verified"),
    ]
    text = tin.news_text("FPT", items)
    assert "&lt;Nghị quyết&gt; &amp; cổ tức" in text
    assert 'href="https://hsx.vn/a?x=1&amp;y=2"' in text and "📎 PDF" in text
    assert text.count("✅") == 2 and text.count("🟢") == 2 and text.count("⚪") == 2  # mỗi loại 1 tin + chú thích
    assert wording.check(text) == []
    assert "Chưa có tin" in tin.news_text("XYZ", [])


def test_news_text_fits_telegram_limit():
    from datetime import datetime

    from bot.handlers import tin
    from bot.services.news import NewsItem

    long = [NewsItem(datetime(2026, 1, 1), "HOSE", "x" * 900, "https://a", "https://b.pdf")] * 8
    assert len(tin.news_text("FPT", long)) <= 4096
