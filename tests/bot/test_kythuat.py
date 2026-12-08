import numpy as np
import pandas as pd
import pytest

from bot import glossary, wording
from bot.handlers import giaithich, kythuat
from bot.services import technical as tech


def prices(n=300, drift=0.001, vol=0.01, seed=1, start=50_000.0, volume=1_000_000.0):
    rng = np.random.default_rng(seed)
    close = start * np.exp(np.cumsum(drift + rng.normal(0, vol, n)))
    return pd.DataFrame(
        {
            "date": pd.bdate_range("2025-01-01", periods=n),
            "open": close,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": volume,
            "value": close * volume,
        }
    )


def test_uptrend_is_positive():
    s = tech.snapshot("AAA", prices(drift=0.004))
    assert s.trend == "TÍCH CỰC"
    assert [m.n for m in s.mas] == [20, 50, 200]
    assert all(m.gap_pct > 0 for m in s.mas)
    assert s.rsi > 50 and s.changes["1 năm"] > 50


def test_downtrend_is_negative():
    s = tech.snapshot("AAA", prices(drift=-0.004))
    assert s.trend == "TIÊU CỰC"
    assert s.rsi < 50


def test_trend_label_rules():
    assert tech.trend_label(100, {20: 90, 50: 95}) == "TÍCH CỰC"
    assert tech.trend_label(100, {20: 110, 50: 95}) == "TRUNG TÍNH"
    assert tech.trend_label(100, {20: 110, 50: 120, 200: 130}) == "TIÊU CỰC"
    assert tech.trend_label(100, {20: 90}) is None  # thiếu MA50


def test_short_history():
    assert tech.snapshot("NEW", prices(n=20)) is None
    s = tech.snapshot("NEW", prices(n=60))
    assert [m.n for m in s.mas] == [20, 50]
    assert "1 năm" not in s.changes
    assert "mới có 60 phiên" in kythuat.kythuat_text(s)


def test_atr_money_and_liquidity_labels():
    s = tech.snapshot("AAA", prices(volume=10_000))  # ~500 triệu đồng/phiên
    assert s.liquidity == "RẤT THẤP"
    assert s.atr_pct == pytest.approx(s.atr / s.close * 100)
    text = kythuat.kythuat_text(s)
    assert "Thanh khoản thấp" in text
    assert "10 triệu đồng cổ phiếu này" in text


def test_squeeze_detected_when_range_narrows():
    df = prices(n=300, vol=0.02)
    df.loc[df.index[-25:], ["open", "high", "low", "close"]] = df["close"].iloc[-26]  # đi ngang tuyệt đối
    assert tech.snapshot("AAA", df).bb_squeeze


@pytest.mark.parametrize("drift", [0.004, -0.004, 0.0])
def test_text_is_safe_and_short(drift):
    s = tech.snapshot("AAA", prices(drift=drift))
    text = kythuat.kythuat_text(s)
    assert text.startswith("📐 <b>AAA</b>")
    assert "🚦 Xu hướng" in text
    assert wording.DISCLAIMER in text
    assert wording.check(text) == []
    assert len(text) <= 4096


def test_terms_and_button():
    s = tech.snapshot("AAA", prices())
    keys = kythuat.kythuat_terms(s)
    assert {"ma", "rsi", "macd", "bollinger", "atr", "thanhkhoan"} <= set(keys)
    assert all(glossary.get(k) for k in keys)
    markup = giaithich.explain_button(keys)
    data = markup.inline_keyboard[0][0].callback_data
    assert data.startswith("gt:") and len(data.encode()) <= 64


def test_mixed_trend_sentence_names_horizons():
    s = tech.snapshot("AAA", prices(drift=-0.004))
    recovering = [
        tech.MovingAverage(20, 90, 5.0),
        tech.MovingAverage(50, 110, -5.0),
        tech.MovingAverage(200, 130, -20.0),
    ]
    text = kythuat._trend_sentence(s.__class__(**{**s.__dict__, "mas": recovering}))
    assert text == (
        "Giá trên MA20 nhưng dưới MA50, MA200: ngắn hạn đang hồi phục, nhưng xu hướng trung hạn và dài hạn vẫn giảm."
    )


def test_no_trade_last_session():
    df = prices()
    df.loc[df.index[-1], "volume"] = 0
    assert "không có giao dịch nào" in kythuat.kythuat_text(tech.snapshot("AAA", df))
