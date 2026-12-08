from datetime import date

import numpy as np
import pandas as pd
import pytest

from bot import wording
from bot.handlers import tongquan
from bot.services import lights as L
from bot.services import overview as OV
from core import paths
from core.calendar import TZ
from core.storage import LocalStorage

# ---------------------------------------------------------------- luật đèn


@pytest.mark.parametrize(
    ("args", "label"),
    [
        ((100, 90, 80, 15, 80), L.POSITIVE),  # 5/5
        ((100, 90, 110, 5, 50), L.NEUTRAL),  # trên MA50, dưới MA200, MA50<MA200, 3 tháng +; hạng giữa bỏ qua → 2/4
        ((70, 90, 110, -20, 10), L.NEGATIVE),
        ((100, 90, None, 5, None), None),  # chỉ 2 điều kiện → chưa đủ
        ((100, 90, None, 5, 70), L.POSITIVE),  # 3/3
    ],
)
def test_trend_light(args, label):
    lt = L.trend_light(L.trend_checks(*args))
    assert lt.label == label


def test_trend_reasons_are_readable():
    lt = L.trend_light(L.trend_checks(100, 90, 110, -12.4, 30))
    assert lt.reasons == [
        "giá trên MA50",
        "giá dưới MA200",
        "MA50 dưới MA200",
        "giảm 12% trong 3 tháng",
        "mạnh hơn 30% số mã",
    ]


@pytest.mark.parametrize(
    ("args", "label", "points"),
    [
        ((1.5, -20, 50e9, False, 1000), L.LOW, 0),
        ((2.6, -20, 50e9, False, 1000), L.MEDIUM, 1),
        ((3.6, -20, 50e9, False, 1000), L.MEDIUM, 2),
        ((3.6, -35, 50e9, False, 1000), L.HIGH, 3),
        ((1.5, -20, 0.5e9, False, 1000), L.MEDIUM, 2),  # thanh khoản rất thấp
        ((1.5, -20, 50e9, True, 1000), L.MEDIUM, 2),  # tin diện cảnh báo
        ((1.5, -55, 3e9, False, 100), L.HIGH, 4),
    ],
)
def test_risk_light(args, label, points):
    fs = L.risk_factors(*args)
    assert sum(f.points for f in fs) == points and L.risk_light(fs).label == label


def test_risk_light_without_data():
    assert L.risk_light([], has_data=False).label is None


# ---------------------------------------------------------------- dựng thẻ từ kho dữ liệu giả


def _prices(n=400, drift=0.001, vol=0.015, value=20e9, seed=0):
    rng = np.random.default_rng(seed)
    c = 50_000 * np.cumprod(1 + rng.normal(drift, vol, n))
    d = pd.bdate_range(end="2026-12-07", periods=n)
    return pd.DataFrame(
        {"date": d, "open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": value / c, "value": value}
    )


def _news(rows):
    df = pd.DataFrame(rows)
    df["published_at"] = pd.to_datetime(df["published_at"]).dt.tz_localize(TZ)
    if "pdf_url" not in df:
        df["pdf_url"] = None
    return df


@pytest.fixture
def store(tmp_path):
    st = LocalStorage(tmp_path)
    st.write_parquet(paths.price_processed("FPT"), _prices())
    st.write_parquet(paths.index_processed("VNINDEX"), _prices(seed=9)[["date", "close"]])
    st.write_parquet(
        paths.FEATURES_TICKERS,
        pd.DataFrame([{"ticker": "FPT", "active": True, "rank_3m": 78.0, "ret_3m": 12.0}]),
    )
    st.write_parquet(
        paths.FEATURES_MARKET,
        pd.DataFrame(
            [{"date": pd.Timestamp("2026-12-07"), "regime": "ĐI NGANG", "regime_reason": "x", "breadth": 47.0}]
        ),
    )
    st.write_parquet(
        paths.FEATURES_SECTORS,
        pd.DataFrame(
            {"sector": ["Công nghệ Thông tin", "Ngân hàng", "Bán lẻ"], "rank": [1, 2, 3], "ret_3m_median": [5.0, 1, -2]}
        ),
    )
    st.write_parquet(
        paths.news_processed("FPT"),
        _news(
            [
                {
                    "news_id": "1",
                    "ticker": "FPT",
                    "published_at": "2026-12-01 17:00",
                    "title": "FPT: Nghị quyết <HĐQT> về hợp đồng",
                    "source": "HOSE",
                    "url": "https://www.hsx.vn/a",
                    "news_type": "contract",
                    "news_group": "important",
                },
                {
                    "news_id": "2",
                    "ticker": "FPT",
                    "published_at": "2026-12-05 09:00",
                    "title": "Báo chí viết về FPT",
                    "source": "CafeF",
                    "url": "https://cafef.vn/b",
                    "news_type": "earnings",
                    "news_group": "important",
                },
                {
                    "news_id": "3",
                    "ticker": "FPT",
                    "published_at": "2026-12-06 09:00",
                    "title": "Thông báo hành chính",
                    "source": "HOSE",
                    "url": "https://www.hsx.vn/c",
                    "news_type": "admin",
                    "news_group": "admin",
                },
            ]
        ),
    )
    return st


def test_build_overview_from_all_sources(store, monkeypatch):
    monkeypatch.setattr(OV.tickers, "sector_of", lambda t: "Công nghệ Thông tin")
    o = OV.build("FPT", store, today=date(2026, 12, 8))
    assert o is not None and o.price.date == date(2026, 12, 7)
    assert o.trend.label is not None and o.risk_light.label == L.LOW
    assert o.rank_3m == 78.0 and o.market.regime == "ĐI NGANG" and o.market.sector_rank == 1
    assert o.news.tier == "official" and o.news.title.startswith("FPT")
    assert o.financial is None  # chưa có BCTC trong kho giả: phần định giá bị bỏ qua
    assert "var" in o.terms and "pe" not in o.terms
    text = tongquan.overview_text(o)
    assert "🚦" in text and "XU HƯỚNG" in text and "RỦI RO THẤP" in text
    assert "mạnh hơn 78% số mã" in text and "Ngành Công nghệ Thông tin: mạnh (hạng 1/3" in text
    assert "✅ 01/12 · hợp đồng" in text and "&lt;HĐQT&gt;" in text  # ưu tiên tin ✅, đã escape
    assert "→ 10 triệu đồng, trong 1 tháng xấu" in text and "Định giá" not in text
    assert wording.check(text) == [] and wording.DISCLAIMER in text and len(text) < 4096


def test_overview_degrades_without_features_and_news(tmp_path):
    st = LocalStorage(tmp_path)
    st.write_parquet(paths.price_processed("NEW"), _prices(n=40, vol=0.05, value=0.3e9))
    o = OV.build("NEW", st, today=date(2026, 12, 8))
    assert o.market is None and o.news is None and o.rank_3m is None
    assert o.risk.var95_month is None  # chưa đủ 1 năm
    assert o.risk_light.label == L.HIGH  # dao động rất mạnh + thanh khoản rất thấp + ít lịch sử
    text = tongquan.overview_text(o)
    assert "Thị trường" not in text and "không có tin quan trọng" in text and "1 tháng xấu" not in text
    assert any("Thanh khoản thấp" in t for t in o.tips) and wording.check(text) == []
    assert OV.build("XYZ", st) is None


def test_trading_status_news_raises_risk_and_tip(store, monkeypatch):
    monkeypatch.setattr(OV.tickers, "sector_of", lambda t: None)
    st = store
    st.write_parquet(
        paths.news_processed("FPT"),
        _news(
            [
                {
                    "news_id": "9",
                    "ticker": "FPT",
                    "published_at": "2026-11-01 09:00",
                    "title": "FPT: Cổ phiếu bị đưa vào diện cảnh báo",
                    "source": "HOSE",
                    "url": "https://www.hsx.vn/z",
                    "news_type": "trading_status",
                    "news_group": "important",
                }
            ]
        ),
    )
    o = OV.build("FPT", st, today=date(2026, 12, 8))
    assert o.trading_status_news and o.risk_light.label == L.MEDIUM
    assert o.tips[0].startswith("Mã có tin về diện cảnh báo/kiểm soát")
    assert o.news is None  # tin cách hơn 30 ngày: không hiện ở "Tin gần đây"


def test_money_format():
    assert tongquan._money(10_000_000) == "10 triệu" and tongquan._money(8_436_000) == "8,4 triệu"
