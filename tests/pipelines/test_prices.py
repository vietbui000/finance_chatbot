from datetime import date, datetime

import pandas as pd
import pytest

from core import paths
from core.calendar import TZ
from core.storage import LocalStorage
from pipelines import prices


class FakeVci:
    """Trả về dữ liệu dựng sẵn theo mã; ghi lại các lần gọi."""

    def __init__(self, series: dict[str, pd.DataFrame]):
        self.series = series
        self.calls: list[tuple[list[str], date, date]] = []

    def ohlcv(self, symbols, start, end=None, timeframe="ONE_DAY"):
        symbols = list(symbols)
        self.calls.append((symbols, start, end))
        out = []
        for s in symbols:
            if s in self.series:
                df = self.series[s]
                df = df[(df.date >= pd.Timestamp(start)) & (df.date <= pd.Timestamp(end))]
                out.append(df.assign(symbol=s))
        return pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=["symbol", *prices.COLUMNS])

    def close(self):
        pass


def bars(start, end, close=100.0):
    d = pd.bdate_range(start, end)
    c = pd.Series(close, index=range(len(d)), dtype="float64")
    return pd.DataFrame({"date": d, "open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1000.0, "value": 1e8})


@pytest.fixture
def st(tmp_path):
    return LocalStorage(tmp_path / "d")


AFTER_CLOSE = datetime(2026, 12, 4, 16, 0, tzinfo=TZ)  # thứ 6, đã chốt phiên


def test_last_final_day_respects_session_end():
    assert prices.last_final_day(datetime(2026, 12, 4, 16, 0, tzinfo=TZ)) == date(2026, 12, 4)
    assert prices.last_final_day(datetime(2026, 12, 4, 10, 0, tzinfo=TZ)) == date(2026, 12, 3)
    assert prices.last_final_day(datetime(2026, 12, 6, 10, 0, tzinfo=TZ)) == date(2026, 12, 4)  # chủ nhật


def test_first_run_fetches_full_history_and_drops_unfinished_bar(st):
    vci = FakeVci({"FPT": bars("2026-11-02", "2026-12-07")})  # có cả nến 07/12 đang chạy
    rep = prices.update(["FPT"], client=vci, storage=st, now=AFTER_CLOSE)
    assert vci.calls[0][1] == prices.HISTORY_START
    df = st.read_parquet(paths.price_processed("FPT"))
    assert df.date.max() == pd.Timestamp("2026-12-04")
    assert rep.updated["FPT"] == len(df)
    assert st.exists(paths.price_raw("FPT", "2026-12-04"))


def test_incremental_appends_new_sessions(st):
    hist = bars("2026-06-01", "2026-12-04")
    st.write_parquet(paths.price_processed("FPT"), hist[hist.date <= "2026-12-01"].reset_index(drop=True))
    vci = FakeVci({"FPT": hist})
    rep = prices.update(["FPT"], client=vci, storage=st, now=AFTER_CLOSE)
    assert len(vci.calls) == 1 and vci.calls[0][1] > prices.HISTORY_START
    assert rep.updated["FPT"] == 3 and rep.refetched == []
    assert st.read_parquet(paths.price_processed("FPT")).date.max() == pd.Timestamp("2026-12-04")


def test_price_adjustment_triggers_full_refetch(st):
    st.write_parquet(paths.price_processed("FPT"), bars("2026-06-01", "2026-12-01", close=100.0))
    vci = FakeVci({"FPT": bars("2026-06-01", "2026-12-04", close=90.0)})  # cổ tức: lịch sử bị điều chỉnh
    rep = prices.update(["FPT"], client=vci, storage=st, now=AFTER_CLOSE)
    assert rep.refetched == ["FPT"]
    assert vci.calls[-1][1] == prices.HISTORY_START
    df = st.read_parquet(paths.price_processed("FPT"))
    assert (df.close == 90.0).all()


def test_missing_symbol_reported(st):
    rep = prices.update(["ZZZ"], client=FakeVci({}), storage=st, now=AFTER_CLOSE)
    assert rep.missing == ["ZZZ"]
    assert not st.exists(paths.price_processed("ZZZ"))


def test_validate_flags_bad_rows():
    df = bars("2026-12-01", "2026-12-04")
    assert prices.validate(df) == []
    df.loc[1, "high"] = 50  # high < close
    df.loc[2, "close"] = 300  # +200%
    issues = prices.validate(df)
    assert any("high/low" in i for i in issues) and any("50%" in i for i in issues)


def test_clean_trims_prelisting_bars_only_when_asked():
    df = bars("2026-12-01", "2026-12-04")
    df.loc[0, "volume"] = 0
    assert len(prices.clean(df, date(2026, 12, 4), trim_leading=True)) == 3
    assert len(prices.clean(df, date(2026, 12, 4))) == 4  # cập nhật tăng dần: giữ phiên không khớp lệnh


def test_clean_repairs_high_low_and_estimates_value():
    df = bars("2026-12-01", "2026-12-02")
    df.loc[0, ["high", "low"]] = [99.0, 101.0]  # nguồn lỗi: high < close, low > close
    out = prices.clean(df, date(2026, 12, 2))
    assert prices.count_hl_fixes(df) == 1 and prices.count_hl_fixes(out) == 0
    assert out.loc[0, "high"] == 101.0 and out.loc[0, "low"] == 99.0
    assert (out["value"] == out["close"] * out["volume"]).all()


def test_clean_normalizes_index_value_in_millions():
    df = bars("2026-12-01", "2026-12-02")
    df["volume"] = 1e6
    df["value"] = [2.5e10, 2.5e4]  # đồng · triệu đồng
    out = prices.clean(df, date(2026, 12, 2), value_mode="normalize")
    assert out["value"].tolist() == [2.5e10, 2.5e10]


def test_full_refresh_replaces_instead_of_merging(st):
    old = bars("2017-07-10", "2026-12-04")
    old.loc[0, "volume"] = 0  # nến rác trước niêm yết trong bản cũ
    st.write_parquet(paths.price_processed("VHM"), old)
    vci = FakeVci({"VHM": old})
    rep = prices.update(["VHM"], full=True, client=vci, storage=st, now=AFTER_CLOSE)
    df = st.read_parquet(paths.price_processed("VHM"))
    assert df.date.min() > pd.Timestamp("2017-07-10")
    assert rep.updated["VHM"] == 0


def test_clean_drops_segment_before_long_gap():
    old = bars("2012-01-02", "2012-03-30", close=8.0)
    new = bars("2018-05-17", "2018-06-29", close=31.0)
    out = prices.clean(pd.concat([old, new], ignore_index=True), date(2018, 6, 29), trim_leading=True)
    assert out.date.min() == pd.Timestamp("2018-05-17")


def test_clean_drops_zero_close_and_fills_bad_ohl():
    df = bars("2026-12-01", "2026-12-03")
    df.loc[1, ["low", "close"]] = [0.0, 0.0]  # nguồn lỗi: close = 0 (như QNS 23/07/2018)
    df.loc[2, "open"] = -1.0  # open âm → lấy theo close
    out = prices.clean(df, date(2026, 12, 3))
    assert len(out) == 2 and pd.Timestamp("2026-12-02") not in set(out["date"])
    assert out.loc[1, "open"] == out.loc[1, "close"]
    assert prices.validate(out) == []


def test_validate_only_reports_fresh_rows():
    df = bars("2026-12-01", "2026-12-04")  # 01 … 04/12
    df.loc[1, ["open", "high", "low", "close"]] = 300  # bước nhảy cũ trong lịch sử (phiên 02 lên, 03 xuống)
    old = df["date"] <= pd.Timestamp("2026-12-03")
    assert prices.validate(df, only=~old) == []  # lịch sử có lỗi nhưng phiên mới (04) ổn → không báo lại
    assert prices.validate(df) == ["2 phiên có giao dịch biến động > 50% (cần kiểm tra)"]
    df.loc[3, ["open", "high", "low", "close"]] = 300  # phiên mới nhảy so với phiên cũ liền trước
    assert prices.validate(df, only=~old) == ["1 phiên có giao dịch biến động > 50% (cần kiểm tra)"]


def test_update_does_not_repeat_old_history_issues(st):
    old = bars("2026-11-24", "2026-12-03")
    old.loc[2, "close"] = 300  # lỗi cũ đã nằm trong kho
    st.write_parquet(paths.price_processed("AAA"), old)
    vci = FakeVci({"AAA": pd.concat([old, bars("2026-12-04", "2026-12-04")], ignore_index=True)})
    rep = prices.update(["AAA"], client=vci, storage=st, now=AFTER_CLOSE)
    assert rep.updated["AAA"] == 1 and "AAA" not in rep.problems


def test_validate_ignores_jumps_on_zero_volume_bars():
    df = bars("2026-12-01", "2026-12-04")
    df.loc[2, ["open", "high", "low", "close", "volume"]] = [300, 300, 300, 300, 0]  # nến không giao dịch, giá lệch
    assert prices.validate(df) == []
