from datetime import date

import pytest

from core import paths


def test_keys_follow_layout():
    assert paths.price_raw("fpt", date(2024, 1, 2)) == "raw/prices/FPT/2024-01-02.parquet"
    assert paths.price_processed("FPT") == "processed/prices/FPT.parquet"
    assert paths.news_pdf("VNM", "12345") == "raw/news/pdf/VNM/12345.pdf"
    assert paths.predictions("forecast_1w", "2024-05-06") == "predictions/forecast_1w/2024-05-06.parquet"
    assert paths.financials_processed("income", "quarter", "HPG") == "processed/financials/income/quarter/HPG.parquet"


@pytest.mark.parametrize("bad", ["", "F", "FPT/../X", "../FPT", "fp t"])
def test_invalid_ticker_rejected(bad):
    with pytest.raises(ValueError):
        paths.price_processed(bad)


@pytest.mark.parametrize("bad", ["..", "a/b", "x\\y", ""])
def test_path_traversal_rejected(bad):
    with pytest.raises(ValueError):
        paths.news_pdf("FPT", bad)


def test_invalid_date_rejected():
    with pytest.raises(ValueError):
        paths.factors("2024-13-01")
