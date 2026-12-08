import pandas as pd

from core import paths
from core.storage import LocalStorage
from pipelines import prices, symbols

ALL = pd.DataFrame(
    [
        {"symbol": "FPT", "type": "STOCK", "board": "HSX", "name": "FPT", "short_name": "FPT", "icb_code2": "9500"},
        {"symbol": "ACB", "type": "STOCK", "board": "HNX", "name": "ACB", "short_name": "ACB", "icb_code2": "8300"},
        {"symbol": "ROS", "type": "STOCK", "board": "DELISTED", "name": "Faros", "short_name": None, "icb_code2": None},
        {"symbol": "FLC", "type": "STOCK", "board": "DELISTED", "name": "FLC", "short_name": None, "icb_code2": None},
        {"symbol": "CFPT2601", "type": "CW", "board": "HSX", "name": "CW", "short_name": None, "icb_code2": None},
        {"symbol": "E1VFVN30", "type": "ETF", "board": "HSX", "name": "ETF", "short_name": None, "icb_code2": None},
        {"symbol": "VCB", "type": "BOND", "board": "BOND", "name": "x", "short_name": None, "icb_code2": None},
    ]
)


def _prices(st, ticker, start, n):
    st.write_parquet(paths.price_processed(ticker), pd.DataFrame({"date": pd.bdate_range(start, periods=n)}))


def test_stocks_keep_listed_and_delisted_only():
    s = symbols.stocks(ALL)
    assert s["symbol"].tolist() == ["ACB", "FLC", "FPT", "ROS"]
    ex = s.set_index("symbol")["exchange"]
    assert ex["ACB"] == "HNX" and ex["FPT"] == "HOSE"  # HSX → HOSE
    assert ex[["FLC", "ROS"]].isna().all()  # đã huỷ: sàn cũ suy từ sự kiện quyền
    assert symbols.delisted(ALL) == ["FLC", "ROS"]


def test_build_adds_price_span_and_universe_is_point_in_time(tmp_path):
    st = LocalStorage(tmp_path)
    _prices(st, "FPT", "2020-01-01", 300)
    _prices(st, "ROS", "2016-09-01", 100)  # đã huỷ: phiên cuối ~01/2017
    df = symbols.build(ALL, st)
    assert list(df.columns) == symbols.COLUMNS
    r = df.set_index("symbol")
    assert r.loc["ROS", "sessions"] == 100 and not r.loc["ROS", "listed"]
    assert r.loc["ACB", "sessions"] == 0 and pd.isna(r.loc["ACB", "first_date"])  # chưa tải giá
    assert symbols.universe("2016-10-03", df) == ["ROS"]  # ROS khi đó còn giao dịch
    assert symbols.universe("2020-06-01", df) == ["FPT"]


def test_update_writes_reference_file(tmp_path):
    class Client:
        def all_symbols(self):
            return ALL

    st = LocalStorage(tmp_path)
    symbols.update(Client(), st)
    assert symbols.load(st)["symbol"].tolist() == ["ACB", "FLC", "FPT", "ROS"]


def test_resolve_tickers_supports_delisted_group():
    class Client:
        def all_symbols(self):
            return ALL

        def group(self, name):
            return ["FPT", "E1VFVN30"]

    assert prices.resolve_tickers(["HOSE", "delisted"], None, Client()) == ["FPT", "FLC", "ROS"]
