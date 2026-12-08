import asyncio
from datetime import date

import pandas as pd
import pytest
from telegram.error import Forbidden, TelegramError

from bot import broadcast, wording
from bot.handlers import start, thitruong
from bot.services import market_summary as MS
from bot.services import users as U
from core import paths
from core.storage import LocalStorage


@pytest.fixture
def store(tmp_path):
    st = LocalStorage(tmp_path)
    d = pd.bdate_range(end="2026-12-08", periods=30)
    st.write_parquet(
        paths.FEATURES_MARKET,
        pd.DataFrame(
            {
                "date": d,
                "close": [1600.0 + i for i in range(30)],
                "ma50": 1650.0,
                "ma200": 1500.0,
                "vol20": 1.0,
                "breadth": [30.0] * 25 + [35.0, 36, 37, 38, 40],
                "regime": "ĐI NGANG",
                "regime_reason": "lý do <x>",
            }
        ),
    )
    st.write_parquet(
        paths.FEATURES_TICKERS,
        pd.DataFrame(
            {
                "ticker": ["A", "B", "C", "D", "E"],
                "date": pd.to_datetime(["2026-12-08"] * 4 + ["2026-12-01"]),
                "active": [True, True, True, False, True],
                "ret_1d": [1.0, -2.0, 0.0, 5.0, 3.0],
            }
        ),
    )
    names = ["N1", "N2", "N3", "N4", "N5", "N6", "N7"]
    st.write_parquet(
        paths.FEATURES_SECTORS,
        pd.DataFrame(
            {
                "sector": names,
                "n": [5, 5, 2, 5, 5, 5, 5],
                "ret_3m_median": [9.0, 8, 7, 6, 5, 4, 3],
                "pct_above_ma50": 50.0,
                "rank": range(1, 8),
            }
        ),
    )
    st.write_parquet(
        paths.index_processed("VN30"),
        pd.DataFrame({"date": pd.to_datetime(["2026-12-05", "2026-12-08"]), "close": [1000.0, 1010.0]}),
    )
    return st


def test_market_summary(store):
    s = MS.build(store)
    assert s.date == date(2026, 12, 8) and s.change_1d == pytest.approx((1629 / 1628 - 1) * 100)
    assert (s.up, s.down, s.flat) == (1, 1, 1)  # D không còn giao dịch, E không có giá phiên này
    assert s.breadth == 40 and s.breadth_before == 30
    assert [x.sector for x in s.strong] == ["N1", "N2", "N4"]  # N3 quá ít mã
    assert [x.sector for x in s.weak] == ["N7", "N6", "N5"]
    assert s.others == [("VN30", 1010.0, pytest.approx(1.0))] and s.above_ma200
    text = thitruong.summary_text(s, thitruong.SUB_HINT)
    assert "ĐI NGANG" in text and "lý do &lt;x&gt;" in text and "+10 điểm so với 5 phiên trước" in text
    assert "1 mã tăng · 1 mã giảm · 1 đứng giá" in text and "/thitruong dangky" in text
    assert wording.check(text) == [] and wording.DISCLAIMER in text


def test_market_summary_missing(tmp_path):
    assert MS.build(LocalStorage(tmp_path)) is None


def test_should_send(store):
    s = MS.build(store)
    d = date(2026, 12, 8)
    assert broadcast.should_send(s, d, d) is None
    assert "không phải" in broadcast.should_send(s, date(2026, 12, 9), date(2026, 12, 9))
    assert broadcast.should_send(s, d, date(2026, 12, 9)).startswith("đã qua")
    assert broadcast.should_send(None, d, d)


class FakeBot:
    def __init__(self, fail: dict[int, Exception]):
        self.fail, self.sent = fail, []

    async def send_message(self, chat_id, text, **kw):
        if chat_id in self.fail:
            raise self.fail[chat_id]
        self.sent.append(chat_id)


def test_send_all_unsubscribes_blocked_users(monkeypatch):
    removed = []
    monkeypatch.setattr(U, "set_setting", lambda uid, key, value: removed.append((uid, key, value)))
    bot = FakeBot({2: Forbidden("blocked"), 3: TelegramError("x")})
    stats = asyncio.run(broadcast.send_all(bot, [1, 2, 3, 4], "hi"))
    assert stats == {"sent": 2, "blocked": 1, "failed": 1} and bot.sent == [1, 4]
    assert removed == [(2, U.MARKET_SUMMARY, None)]


def test_help_texts_fit_telegram():
    assert len(start.HELP_TEXT) < 4096 and len(start.START_TEXT) < 4096
    assert wording.check(start.HELP_TEXT) == [] and "/kiemtra" in start.HELP_TEXT and "/xoadulieu" in start.HELP_TEXT
