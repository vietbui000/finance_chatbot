import pandas as pd
import pytest

from bot.services import market
from core import paths
from core.storage import LocalStorage


def _prices(n: int = 300, start: float = 50_000) -> pd.DataFrame:
    dates = pd.bdate_range("2025-01-01", periods=n)
    close = [start + 100 * i for i in range(n)]
    return pd.DataFrame(
        {
            "date": dates,
            "open": close,
            "high": [c + 500 for c in close],
            "low": [c - 500 for c in close],
            "close": close,
            "volume": [1_000_000.0] * (n - 1) + [2_000_000.0],
            "value": [c * 1e6 for c in close],
        }
    )


@pytest.fixture(autouse=True)
def _no_cache():
    market._available_cache.clear()
    yield
    market._available_cache.clear()


@pytest.fixture
def storage(tmp_path):
    s = LocalStorage(tmp_path)
    s.write_parquet(paths.price_processed("FPT"), _prices())
    s.write_parquet(paths.price_processed("FTS"), _prices(10))
    return s


def test_available_and_resolve(storage):
    assert market.available(storage) == ["FPT", "FTS"]
    assert market.resolve(" fpt ", storage).ticker == "FPT"
    r = market.resolve("FPX", storage)
    assert r.ticker is None and "FPT" in r.suggestions


def test_resolve_known_ticker_without_data(storage):
    r = market.resolve("VCB", storage)
    assert r.ticker is None and r.known


def test_resolve_garbage(storage):
    r = market.resolve("<b>", storage)
    assert r.ticker is None and not r.known


def test_snapshot(storage):
    df = market.load_prices("FPT", storage)
    s = market.snapshot("FPT", df)
    assert s.close == 50_000 + 100 * 299
    assert s.change == 100
    assert s.change_pct == pytest.approx(100 / (50_000 + 100 * 298) * 100)
    assert s.volume_ratio == pytest.approx(2.0)
    assert s.high_52w == s.close + 500
    assert s.low_52w == 50_000 + 100 * 50 - 500  # 250 phiên gần nhất
    assert s.sessions == 300


def test_snapshot_short_history(storage):
    s = market.snapshot("FTS", market.load_prices("FTS", storage))
    assert s.sessions == 10 and s.volume_ratio == pytest.approx(2.0)


def test_snapshot_empty():
    with pytest.raises(ValueError):
        market.snapshot("FPT", _prices().iloc[:0])


def test_available_is_cached(storage, monkeypatch):
    assert market.available(storage) == ["FPT", "FTS"]
    storage.write_parquet(paths.price_processed("VCB"), _prices(5))
    assert market.available(storage) == ["FPT", "FTS"]  # còn trong 10 phút → dùng bản nhớ
    monkeypatch.setattr(market, "AVAILABLE_TTL", 0)
    assert market.available(storage) == ["FPT", "FTS", "VCB"]


def test_suggest_prefers_same_prefix():
    have = ["VPX", "PXT", "PXS", "FPT", "FTS", "UCT"]
    assert market.suggest("FPX", have)[0] == "FPT"


def test_news_service_latest_first(tmp_path):
    from datetime import datetime

    from bot.services import news as news_svc
    from core.calendar import TZ

    st = LocalStorage(tmp_path)
    df = pd.DataFrame(
        {
            "news_id": ["1", "2", "3", "4", "5"],
            "ticker": ["FPT"] * 5,
            "published_at": [datetime(2026, 1, d, tzinfo=TZ) for d in (1, 3, 2, 4, 5)],
            "source": ["HOSE", "CafeF", None, None, "HOSE"],
            "title": ["a", "b", "c", "", "e"],  # tin 4: tín hiệu tự sinh không tiêu đề → bỏ
            "url": ["https://x", None, "javascript:alert(1)", None, "https://www.hsx.vn/e"],
            "pdf_url": [None, "https://p.pdf", None, None, None],
        }
    )
    st.write_parquet(paths.news_processed("FPT"), df)
    items = news_svc.latest("FPT", 3, st)
    assert [i.title for i in items] == ["e", "b", "c"]
    assert [i.badge for i in items] == ["✅", "⚪", "⚪"] and items[0].official
    assert items[2].url is None and items[2].source == "Khác"  # link lạ bị bỏ
    assert news_svc.has_news("FPT", st) and not news_svc.has_news("<b>", st)
