import numpy as np
import pandas as pd
import pytest


def make_panel(n_tickers: int = 40, start: str = "2019-01-01", end: str = "2023-12-31", seed: int = 0) -> pd.DataFrame:
    """Giá ngẫu nhiên (bước ngẫu nhiên, không có quy luật nào để học): date, ticker, adj_close, value."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, end)
    rows = []
    for k in range(n_tickers):
        r = rng.normal(0.0003, 0.02, len(dates))
        close = 20 * np.cumprod(1 + r)
        rows.append(pd.DataFrame({"date": dates, "ticker": f"T{k:03d}", "adj_close": close, "value": 10e9}))
    return pd.concat(rows, ignore_index=True)


@pytest.fixture(scope="session")
def panel() -> pd.DataFrame:
    return make_panel()
