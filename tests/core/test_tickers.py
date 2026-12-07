import pytest

from core import tickers


def test_real_file_loads():
    all_t = tickers.all_tickers()
    assert len(all_t) > 1000
    assert "exchanges" not in {s.lower() for s in tickers.sectors()}
    assert tickers.is_valid(" fpt ")
    assert tickers.sector_of("FPT") == "Công nghệ Thông tin"
    assert "FPT" in tickers.tickers_in("Công nghệ Thông tin")
    assert not tickers.is_valid("ZZZZ")


def test_duplicate_ticker_across_sectors_rejected(tmp_path):
    f = tmp_path / "t.yaml"
    f.write_text("exchanges: [HOSE]\nA:\n  - AAA\nB:\n  - AAA\n", encoding="utf-8")
    with pytest.raises(ValueError, match="AAA"):
        tickers.load_sectors(f)
