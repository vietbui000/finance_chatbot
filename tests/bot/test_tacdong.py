"""/tacdong: tác động của tin gần đây (bot/services/impact.py, bot/handlers/tacdong.py)."""

import re
from datetime import date

import numpy as np
import pandas as pd
import pytest

from bot import wording
from bot.handlers import tacdong as TD
from bot.services import impact as IM
from core import paths
from core.storage import LocalStorage
from ml.event import stats as S

TODAY = date(2026, 12, 10)
TZ = "Asia/Ho_Chi_Minh"


def _stat(source, kind, dim="all", bucket=S.ALL, liq="all", mean=0.0, n=100, lo=None, hi=None):
    return {
        "source": source,
        "kind": kind,
        "dim": dim,
        "bucket": bucket,
        "liq": liq,
        "window": "0_3",
        "n": n,
        "mean": mean,
        "pos": 0.5,
        "ci_lo": mean - 0.002 if lo is None else lo,
        "ci_hi": mean + 0.002 if hi is None else hi,
        "enough": n >= S.MIN_N,
    }


STATS = pd.DataFrame(
    [
        _stat("news", "admin", mean=-0.003),
        _stat("news", "admin", liq="≥ 5 tỷ", mean=-0.004),
        _stat("news", "mna", liq="≥ 5 tỷ", mean=0.004),
        _stat("structured", "insider_trade", liq="≥ 5 tỷ", mean=-0.001),
        _stat("structured", "insider_trade", "dir_stage", "buy/registered", "≥ 5 tỷ", mean=0.007),
        _stat("structured", "insider_trade", "dir_stage", "sell/registered", "≥ 5 tỷ", mean=-0.008, n=10),
        _stat("structured", "insider_trade", "dir_stage", "sell/registered", "all", mean=-0.007),
        _stat("structured", "earnings", "sue", "> 2", "≥ 5 tỷ", mean=0.01, n=12),
    ]
)


def test_history_falls_back_size_then_liquidity():
    h = IM.history(STATS, "structured", "insider_trade", "dir_stage", "buy/registered", "≥ 5 tỷ")
    assert h.mean == 0.007 and h.same_size
    h = IM.history(STATS, "structured", "insider_trade", "dir_stage", "sell/registered", "≥ 5 tỷ")
    assert h.mean == -0.007 and h.same_size  # nhóm thanh khoản ít mẫu → cùng mức, mọi thanh khoản
    h = IM.history(STATS, "structured", "earnings", "sue", "> 2", "≥ 5 tỷ")
    assert h is None  # không dòng nào đủ dữ liệu
    h = IM.history(STATS, "structured", "insider_trade", "dir_stage", "buy/done", "≥ 5 tỷ")
    assert h.mean == -0.001 and not h.same_size  # không có nhóm độ lớn → cả loại
    assert IM.baseline(STATS, "≥ 5 tỷ") == -0.004 and IM.baseline(STATS, "1–5 tỷ") == -0.003


def test_versus_baseline():
    h = IM.History(0.01, 0.55, 500, 0.004, 0.016, True)
    assert h.versus(-0.003) == 1 and h.versus(0.02) == -1 and h.versus(0.01) == 0 and h.versus(None) is None


def test_dedupe_same_event_and_insider_news():
    day = pd.Timestamp("2026-10-29")
    ev = pd.DataFrame(
        {
            "kind": ["earnings", "earnings", "insider_trade", "insider_trade", "mna", "mna"],
            "structured": [True, False, True, False, False, False],
            "published_at": [day, day + pd.Timedelta(hours=15), day, day + pd.Timedelta(hours=9), day, day],
            "day0": [day, day + pd.Timedelta(days=1), day, day, day, day],  # tin KQKD sau 14:45 → phiên sau
            "news_id": [None, "n1", "n2", "n2", "n3", "n4"],
        }
    )
    out = IM.dedupe(ev)
    assert out["kind"].tolist().count("earnings") == 1 and out.loc[out["kind"] == "earnings", "structured"].all()
    assert out.loc[out["kind"] == "insider_trade", "structured"].tolist() == [True]
    assert (out["kind"] == "mna").sum() == 1  # hai tin cùng loại cùng phiên → một
    assert out.loc[out["kind"] == "earnings", "news_type"].iloc[0] == "earnings"


def test_detail_text():
    assert IM.detail({"kind": "cash_dividend", "cash": 1500.0, "yield": 0.028}) == "1.500 đ/cp, ≈ 2,8% giá"
    s = IM.detail({"kind": "insider_trade", "direction": "sell", "stage": "registered", "qty": 1e5, "pct_shares": 1e-5})
    assert s == "đăng ký bán 100.000 cp (< 0,01% số cổ phiếu)"
    s = IM.detail({"kind": "earnings", "sue": 2.5, "growth": 0.91})
    assert s == "lợi nhuận quý cao hơn nhiều so với cùng kỳ · LN 4 quý +91% so với cùng kỳ"
    assert IM.detail({"kind": "rights", "ratio": 0.5, "rights_price": 10000.0, "discount": 0.6}) == (
        "tỉ lệ 50%, giá mua 10.000 đ (thấp hơn thị giá 60%)"
    )


@pytest.fixture
def store(tmp_path):
    st = LocalStorage(tmp_path)
    rng = np.random.default_rng(0)
    d = pd.bdate_range("2025-06-02", "2026-12-10")
    m = rng.normal(0, 0.01, len(d))
    idx = 1000 * np.cumprod(1 + m)
    r = m + rng.normal(0, 0.002, len(d))  # beta 1 + nhiễu nhỏ
    jump_at = d.get_loc(pd.Timestamp("2026-11-02"))
    r[jump_at] += 0.05  # tin đăng ký mua 02/11 trước giờ đóng cửa → +5% ngay phiên đó
    close = 20000 * np.cumprod(1 + r)
    st.write_parquet(paths.index_processed("VNINDEX"), pd.DataFrame({"date": d, "close": idx}))
    st.write_parquet(
        paths.price_processed("AAA"),
        pd.DataFrame(
            {"date": d, "open": close, "high": close, "low": close, "close": close, "volume": 1e6, "value": 2e10}
        ),
    )
    news = pd.DataFrame(
        {
            "news_id": ["a", "b", "c", "d"],
            "ticker": "AAA",
            "published_at": pd.to_datetime(
                ["2026-11-02 10:00", "2026-11-20 09:00", "2026-12-10 16:00", "2026-12-01 09:00"]
            ).tz_localize(TZ),
            "title": [
                "AAA: Chủ tịch HĐQT đăng ký mua 1 triệu cổ phiếu",
                "AAA: Nghị quyết HĐQT về góp vốn thành lập công ty con",
                "AAA: Nghị quyết HĐQT về sáp nhập",
                "AAA: Thông báo thay đổi địa chỉ",
            ],
            "source": "HOSE",
            "news_type": ["insider_trade", "mna", "mna", "admin"],
            "news_group": ["important", "important", "important", "admin"],
        }
    )
    st.write_parquet(paths.news_processed("AAA"), news)
    st.write_parquet(paths.EVENT_STATS, STATS)
    return st


def test_ticker_impact_end_to_end(store):
    t = IM.ticker_impact("AAA", store, TODAY)
    assert t.liq == "≥ 5 tỷ" and t.baseline == -0.004 and t.has_stats
    kinds = [(e.published_at.date(), e.kind, e.structured) for e in t.events]
    assert kinds == [  # mới nhất trước; tin hành chính không hiện; tin nội bộ thành sự kiện có độ lớn
        (date(2026, 12, 10), "mna", False),
        (date(2026, 11, 20), "mna", False),
        (date(2026, 11, 2), "insider_trade", True),
    ]
    today_news, mna, insider = t.events
    assert today_news.reaction is None  # sau giờ đóng cửa hôm nay: chưa có phiên
    assert insider.reaction.car == pytest.approx(0.05, abs=0.01) and insider.reaction.sessions == 4
    assert insider.history.mean == 0.007 and insider.history.same_size
    assert insider.detail.startswith("đăng ký mua 1.000.000 cp")
    assert mna.history.mean == 0.004
    assert t.match(pd.Timestamp("2026-11-02 10:00", tz=TZ), "insider_trade") is insider
    assert t.match(pd.Timestamp("2026-11-03"), "insider_trade") is None


def test_ticker_impact_without_stats_or_prices(store, tmp_path):
    store.delete(paths.EVENT_STATS)
    t = IM.ticker_impact("AAA", store, TODAY)
    assert not t.has_stats and all(e.history is None for e in t.events) and t.events[-1].reaction is not None
    assert IM.ticker_impact("ZZZ", store, TODAY) is None
    text = TD.impact_text(t, TODAY)
    assert "Chưa có thống kê lịch sử" in text and "Mốc so sánh" not in text


def test_impact_text(store):
    t = IM.ticker_impact("AAA", store, TODAY)
    text = TD.impact_text(t, TODAY)
    assert wording.check(text) == [] and len(text) <= 4096
    assert "chưa có phiên giao dịch sau tin" in text
    assert "đăng ký mua 1.000.000 cp" in text
    assert re.search(r"giá sau tin <b>\+[45],\d%</b> sau 4 phiên", text)  # +5% cài sẵn ± nhiễu
    assert "lần giao dịch nội bộ cùng mức trước đây: TB +0,7%" in text and "→ cao hơn tin thường" in text
    assert "Mốc so sánh: tin thường (thông báo hành chính) TB −0,4%" in text
    empty = IM.TickerImpact("AAA", 2e10, "≥ 5 tỷ", -0.004, True)
    assert "Không có tin quan trọng" in TD.impact_text(empty, TODAY)
    low = IM.TickerImpact("AAA", 5e8, "all", -0.003, True)
    assert "thanh khoản thấp" in TD.impact_text(low, TODAY)


def test_pct():
    assert TD.pct(0.0241) == "+2,4%" and TD.pct(-0.0031) == "−0,3%" and TD.pct(0.0004) == "0,0%"
