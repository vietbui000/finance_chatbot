import pandas as pd

from ml.common.leakage import default_cutoffs, point_in_time_violations


def _with(panel: pd.DataFrame, fn) -> pd.DataFrame:
    df = panel[panel["ticker"].isin(["T000", "T001", "T002"])].sort_values(["ticker", "date"])
    out = df[["ticker", "date"]].copy()
    out["f"] = df.groupby("ticker")["adj_close"].transform(fn)
    return out


def test_point_in_time_feature_passes(panel):
    raw = panel[panel["ticker"].isin(["T000", "T001", "T002"])]
    cut = default_cutoffs(raw["date"])
    assert len(cut) == 4
    ok = point_in_time_violations(lambda r: _with(r, lambda s: s.rolling(20).mean() / s - 1), raw, cut)
    assert ok.empty


def test_future_shift_is_caught(panel):
    raw = panel[panel["ticker"].isin(["T000", "T001", "T002"])]
    bad = point_in_time_violations(lambda r: _with(r, lambda s: s.shift(-5) / s - 1), raw, default_cutoffs(raw["date"]))
    assert not bad.empty and set(bad["feature"]) == {"f"}
    assert (bad["rows"] == 15).all()  # 5 phiên cuối × 3 mã ở mỗi mốc cắt


def test_full_sample_normalisation_is_caught(panel):
    raw = panel[panel["ticker"].isin(["T000", "T001", "T002"])]
    bad = point_in_time_violations(lambda r: _with(r, lambda s: (s - s.mean()) / s.std()), raw, ["2021-06-30"])
    assert not bad.empty


def test_missing_rows_are_reported(panel):
    raw = panel[panel["ticker"] == "T000"]

    def build(r):
        out = _with(r, lambda s: s)
        return out if len(r) < len(raw) else out.iloc[1:]  # bản đầy đủ làm mất một dòng cũ

    bad = point_in_time_violations(build, raw, ["2021-06-30"])
    assert bad["feature"].tolist() == ["<dòng>"]
