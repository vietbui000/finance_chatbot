import numpy as np
import pandas as pd
import pytest

from core import paths
from core.storage import LocalStorage
from pipelines import corporate_actions as CA
from pipelines import unadjusted as U


def snap(p, exchange="HOSE"):
    t = U.tick(p, exchange)
    return float(np.round(p / t) * t)


def action(ex, kind, ratio=0.0, cash=0.0, price=None, exchange=None, title=""):
    return {
        "event_id": f"{kind}-{ex}",
        "ex_date": pd.Timestamp(ex),
        "record_date": pd.NaT,
        "public_date": pd.NaT,
        "kind": kind,
        "ratio": ratio,
        "cash": cash,
        "rights_price": price,
        "exchange": exchange,
        "title": title,
    }


def make_market(actions, n=400, start_price=24_000.0, seed=1, exchange="HOSE", apply=None):
    """Giá gốc ngẫu nhiên trên bước giá + giá điều chỉnh theo đúng cách của Vietcap.

    `apply`: các ngày GDKHQ mà Vietcap đã điều chỉnh (mặc định: tất cả).
    """
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2024-01-01", periods=n)
    acts = U.actions_by_day(pd.DataFrame(actions))
    raw = np.empty(n)
    p = start_price
    factors = {}
    for i, d in enumerate(dates):
        if d in acts and i:
            a = acts[d]
            factors[d] = round(U.ref_factor(raw[i - 1], a), U.ROUND)
            p = snap(raw[i - 1] * U.ref_factor(raw[i - 1], a), exchange)
        else:
            p = snap(p * (1 + rng.normal(0, 0.015)), exchange)
        raw[i] = p
    adj = raw.copy()
    for d, f in factors.items():
        if apply is None or d in apply:
            adj[dates < d] *= f
    df = pd.DataFrame({"date": dates, "open": adj, "high": adj * 1.01, "low": adj * 0.99, "close": adj})
    return df, raw, dates


ACTIONS = [
    action("2024-03-04", CA.CASH_DIVIDEND, cash=1000),
    action("2024-06-03", CA.BONUS, ratio=0.15),
    action("2024-09-02", CA.RIGHTS, ratio=0.2, price=15_000.0),
    action("2024-09-02", CA.CASH_DIVIDEND, cash=500),  # trùng ngày với quyền mua
    action("2024-11-04", CA.ESOP, ratio=0.01),  # ESOP không điều chỉnh giá
]


def test_rebuild_recovers_raw_prices_exactly():
    adj, raw, _ = make_market(ACTIONS)
    r = U.rebuild(adj, pd.DataFrame(ACTIONS), "HOSE")
    assert r.prices["verified"].all()
    np.testing.assert_allclose(r.prices["close"], raw, atol=0.01)
    assert {s for _, s, _ in r.events} <= {U.FORMULA, U.SEARCHED}
    assert len(r.events) == 3  # ba ngày GDKHQ có điều chỉnh, không tính ESOP


def test_rebuild_detects_event_not_yet_applied_by_source():
    newest = pd.Timestamp("2024-09-02")
    adj, raw, _ = make_market(ACTIONS, apply={pd.Timestamp("2024-03-04"), pd.Timestamp("2024-06-03")})
    r = U.rebuild(adj, pd.DataFrame(ACTIONS), "HOSE")
    status = {d: s for d, s, _ in r.events}
    assert status[str(newest.date())] == U.NOT_APPLIED
    assert r.prices["verified"].all()
    np.testing.assert_allclose(r.prices["close"], raw, atol=0.01)


def test_unknown_event_leaves_segment_empty_instead_of_guessing():
    hidden = action("2024-06-03", CA.BONUS, ratio=0.5)
    adj, _, dates = make_market([hidden])
    # Nguồn sự kiện ghi sai tỉ lệ → không khớp bước giá → không đoán giá gốc
    wrong = [action("2024-06-03", CA.BONUS, ratio=0.2)]
    r = U.rebuild(adj, pd.DataFrame(wrong), "HOSE")
    before = r.prices["date"] < pd.Timestamp("2024-06-03")
    assert r.events[0][1] == U.UNVERIFIED
    assert r.prices.loc[before, "close"].isna().all()
    assert not r.prices.loc[before, "verified"].any()
    assert r.prices.loc[~before, "verified"].all()


def test_future_events_are_ignored():
    adj, raw, _ = make_market(ACTIONS[:1])
    future = ACTIONS[:1] + [action("2030-01-02", CA.CASH_DIVIDEND, cash=2000)]
    r = U.rebuild(adj, pd.DataFrame(future), "HOSE")
    np.testing.assert_allclose(r.prices["close"], raw, atol=0.01)


def _pre_applied_market(apply_upcoming: bool):
    """BID 08/12/2026: GDKHQ ngay sau phiên cuối; Vietcap có thể đã chia cả lịch sử cho f."""
    adj, raw, dates = make_market(ACTIONS[:1])
    ex = dates[-1] + pd.offsets.BDay(1)  # phiên GDKHQ chưa chốt nên chưa có trong dữ liệu
    upcoming = action(str(ex.date()), CA.STOCK_DIVIDEND, ratio=0.18)
    f = round(U.ref_factor(raw[-1], U.actions_by_day(pd.DataFrame([upcoming]))[ex]), U.ROUND)
    if apply_upcoming:
        adj = adj.assign(**{c: adj[c] * f for c in ("open", "high", "low", "close")})
    return adj, raw, pd.DataFrame([ACTIONS[0], upcoming]), f


def test_upcoming_event_already_applied_by_vietcap():
    adj, raw, acts, f = _pre_applied_market(apply_upcoming=True)
    r = U.rebuild(adj, acts, "HOSE")
    assert r.verified_share > 0.99
    np.testing.assert_allclose(r.prices["close"], raw, atol=0.01)
    assert (r.events[0][1], r.events[0][2]) == (U.PREAPPLIED, f)


def test_upcoming_event_not_yet_applied_is_left_alone():
    adj, raw, acts, _ = _pre_applied_market(apply_upcoming=False)
    r = U.rebuild(adj, acts, "HOSE")
    assert r.verified_share > 0.99
    np.testing.assert_allclose(r.prices["close"], raw, atol=0.01)
    assert all(status != U.PREAPPLIED for _, status, _ in r.events)


def test_exchange_history_from_move_and_delisting():
    acts = pd.DataFrame(
        [
            action("2020-12-29", CA.DELISTING, exchange="HNX"),
            action("2021-01-08", CA.MOVE, exchange="HOSE"),
        ]
    )
    dates = pd.to_datetime(["2020-12-28", "2021-01-07", "2021-01-08", "2021-02-01"]).to_numpy()
    assert list(U.exchange_history(dates, acts, "HOSE")) == ["HNX", "HNX", "HOSE", "HOSE"]
    # Không biết sàn cũ → None (kiểm chứng theo bội số 10 đ, không gắn cờ trần/sàn)
    only_move = acts[acts["kind"] == CA.MOVE]
    assert list(U.exchange_history(dates, only_move, "HOSE")) == [None, None, "HOSE", "HOSE"]


def test_exchange_history_delisting_without_move():
    # NHH: lên UPCOM 09/2017, huỷ đăng ký UPCOM 12/2019 (không có sự kiện chuyển sàn), nay trên HOSE
    acts = pd.DataFrame(
        [
            action("2017-09-08", CA.LISTING, exchange="UPCOM"),
            action("2019-12-05", CA.DELISTING, exchange="UPCOM"),
        ]
    )
    dates = pd.to_datetime(["2018-01-02", "2019-12-04", "2019-12-17"]).to_numpy()
    assert list(U.exchange_history(dates, acts, "HOSE")) == ["UPCOM", "UPCOM", "HOSE"]


def test_limits_use_snapped_reference_and_flag_ceiling_floor():
    dates = pd.bdate_range("2025-04-01", periods=4)
    close = np.array([60_000.0, 64_200.0, 60_000.0, 55_800.0]) * (1 + 1e-7)  # sai số dấu phẩy động
    df = pd.DataFrame({"date": dates, "close": close, "verified": True})
    out = U.add_limits(df, {}, np.array(["HOSE"] * 4, dtype=object))
    assert out["ref"].tolist()[1:] == [60_000.0, 64_200.0, 60_000.0]
    assert out["ceiling"].iloc[1] == 64_200.0 and out["floor"].iloc[1] == 55_800.0
    assert out["at_ceiling"].tolist()[1:] == [True, False, False]
    assert out["floor"].iloc[2] == 59_800.0  # 64.200 × 0,93 = 59.706 → làm tròn lên bước 100 đ
    assert out["at_floor"].tolist()[1:] == [False, False, True]
    assert U.outside_band(out).empty


def test_limits_skip_upcom_unknown_exchange_and_exchange_switch():
    dates = pd.bdate_range("2025-04-01", periods=3)
    df = pd.DataFrame({"date": dates, "close": [20_000.0, 21_000.0, 21_400.0], "verified": True})
    out = U.add_limits(df, {}, np.array(["UPCOM"] * 3, dtype=object))
    assert out["ceiling"].isna().all()
    out = U.add_limits(df, {}, np.array(["HNX", "HOSE", "HOSE"], dtype=object))
    assert pd.isna(out["ceiling"].iloc[1]) and out["ceiling"].iloc[2] == 22_450.0


def test_limits_penny_stock_moves_at_least_one_tick():
    # ACM ~700 đ trên HNX: 10% = 70 đ < bước giá 100 đ → trần/sàn = tham chiếu ± 100 đ
    dates = pd.bdate_range("2019-04-01", periods=3)
    df = pd.DataFrame({"date": dates, "close": [700.0, 800.0, 700.0], "verified": True})
    out = U.add_limits(df, {}, np.array(["HNX"] * 3, dtype=object))
    assert out["ceiling"].iloc[1] == 800.0 and out["floor"].iloc[1] == 600.0
    assert out["at_ceiling"].iloc[1] and out["at_floor"].iloc[2]
    assert U.outside_band(out).empty


def test_limits_hose_old_ticks_before_september_2016():
    # VNH 08/2015: bước giá HOSE cũ 100 đ → 1.400 × 7% = 98 đ < 100 → trần 1.500
    dates = pd.bdate_range("2015-08-24", periods=2)
    df = pd.DataFrame({"date": dates, "close": [1_400.0, 1_500.0], "verified": True})
    out = U.add_limits(df, {}, np.array(["HOSE"] * 2, dtype=object))
    assert out["ceiling"].iloc[1] == 1_500.0 and out["floor"].iloc[1] == 1_300.0
    # 60.000 đ: bước cũ 500 đ → trần 64.000 (bước mới 100 đ cho 64.200)
    df = pd.DataFrame({"date": dates, "close": [60_000.0, 64_000.0], "verified": True})
    out = U.add_limits(df, {}, np.array(["HOSE"] * 2, dtype=object))
    assert out["ceiling"].iloc[1] == 64_000.0 and out["floor"].iloc[1] == 56_000.0


def test_limits_reference_on_ex_date_follows_exchange_formula():
    dates = pd.bdate_range("2025-06-02", periods=2)
    df = pd.DataFrame({"date": dates, "close": [30_000.0, 29_000.0], "verified": True})
    acts = U.actions_by_day(pd.DataFrame([action(str(dates[1].date()), CA.CASH_DIVIDEND, cash=1000)]))
    out = U.add_limits(df, acts, np.array(["HOSE"] * 2, dtype=object))
    assert out["ref"].iloc[1] == 29_000.0


def test_update_writes_unadjusted_file(tmp_path):
    st = LocalStorage(tmp_path)
    adj, _, _ = make_market(ACTIONS)
    st.write_parquet(paths.price_processed("AAA"), adj)
    st.write_parquet(paths.corporate_actions("AAA"), pd.DataFrame(ACTIONS))
    rep = U.update(["AAA", "ZZZ"], exchanges={"AAA": "HOSE"}, storage=st)
    assert rep.verified["AAA"] == pytest.approx(1.0)
    assert rep.missing == ["ZZZ"]
    out = st.read_parquet(paths.price_unadjusted("AAA"))
    assert {"close", "adj_close", "factor", "exchange", "verified", "ceiling", "at_floor"} <= set(out.columns)


def test_duplicate_events_from_source_counted_once():
    bonus = action("2024-06-03", CA.BONUS, ratio=0.03)
    adj, raw, _ = make_market([bonus])
    dup = dict(bonus, event_id="khác-id")
    r = U.rebuild(adj, pd.DataFrame([bonus, dup]), "HOSE")
    assert r.prices["verified"].all()
    np.testing.assert_allclose(r.prices["close"], raw, atol=0.01)


def test_two_real_dividends_on_same_day_both_count():
    a = action("2024-06-03", CA.CASH_DIVIDEND, cash=700, title="Cả năm 2017 - 700 VND")
    b = action("2024-06-03", CA.CASH_DIVIDEND, cash=700, title="Cả năm 2018 - 700 VND")
    b["event_id"] = "khác-id"
    adj, raw, _ = make_market([a, b])
    r = U.rebuild(adj, pd.DataFrame([a, b]), "HOSE")
    assert r.prices["verified"].all()
    np.testing.assert_allclose(r.prices["close"], raw, atol=0.01)


def test_source_skipping_one_same_day_event_is_detected():
    big = action("2024-06-03", CA.BONUS, ratio=0.2147, title="thưởng 21,47%")
    cash = action("2024-06-03", CA.CASH_DIVIDEND, cash=2500, title="tiền 2.500")
    small = action("2024-06-03", CA.BONUS, ratio=0.0103, title="thưởng 1,03%")
    adj, raw, _ = make_market([big, cash], start_price=180_000.0)  # nguồn chỉ áp hai sự kiện
    r = U.rebuild(adj, pd.DataFrame([big, cash, small]), "HOSE")
    assert r.events[0][1] == U.PARTIAL
    assert r.prices["verified"].all()
    np.testing.assert_allclose(r.prices["close"], raw, atol=0.01)


def test_exchange_overrides_replace_wrong_source_exchange():
    dates = pd.to_datetime(["2014-02-05", "2019-05-23", "2019-05-31"]).to_numpy()
    exch = np.array(["HOSE", "HOSE", "UPCOM"], dtype=object)
    spans = [{"exchange": "HNX", "until": "2019-05-24", "reason": "giá theo biên độ HNX"}]
    assert list(U.apply_overrides(dates, exch, spans)) == ["HNX", "HNX", "UPCOM"]
    spans = [{"exchange": "HNX", "since": "2019-01-01", "until": "2019-05-24", "reason": "x"}]
    assert list(U.apply_overrides(dates, exch, spans)) == ["HOSE", "HNX", "UPCOM"]


def test_override_config_is_valid_and_requires_reason(tmp_path):
    assert U.load_overrides()["DCS"][0]["exchange"] == "HNX"  # file thật đọc được
    bad = tmp_path / "o.yaml"
    bad.write_text("ABC:\n  - exchange: HNX\n", encoding="utf-8")
    with pytest.raises(ValueError, match="reason"):
        U.load_overrides(bad)


def test_rebuild_uses_overrides_for_limits():
    dates = pd.bdate_range("2018-03-01", periods=3)
    adj = pd.DataFrame(
        {"date": dates, "open": 10_000.0, "high": 11_000.0, "low": 10_000.0, "close": [10_000.0, 10_900.0, 10_900.0]}
    )  # +9%: vượt HOSE ±7%, trong HNX ±10%
    hose = U.rebuild(adj, None, "HOSE")
    hnx = U.rebuild(adj, None, "HOSE", [{"exchange": "HNX", "reason": "x"}])
    assert len(U.outside_band(hose.prices)) == 1 and U.outside_band(hnx.prices).empty


def test_reference_snap_is_stable_under_float_noise():
    # BID 07/08/2014: 14.750 đ đúng nửa bước giá HOSE cũ (100 đ); sai số ± vài phần nghìn đồng
    # từ hệ số điều chỉnh không được làm giá tham chiếu (và trần/sàn) đổi giữa hai lần chạy.
    ex = np.array(["HOSE", "HOSE"], dtype=object)
    d = pd.to_datetime(["2014-08-07", "2014-08-07"]).to_numpy()
    out = U._snap(np.array([14_750.004455, 14_749.998245]), ex, d)
    assert out[0] == out[1]
    assert out[0] == 14_800.0  # nửa bước làm tròn lên như sở


def test_reference_half_tick_rounds_up_like_exchange():
    # MWG 16/06/2022 chia 1:1: tham chiếu 147.700 / 2 = 73.850 → 73.900 (trần 79.000, phiên đó tăng trần)
    ex = np.array(["HOSE"], dtype=object)
    d = pd.to_datetime(["2022-06-16"]).to_numpy()
    assert U._snap(np.array([73_850.0]), ex, d)[0] == 73_900.0
