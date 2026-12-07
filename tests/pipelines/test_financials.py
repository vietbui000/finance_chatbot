from datetime import date, datetime

import pandas as pd
import pytest

from core import paths
from core.calendar import TZ
from core.storage import LocalStorage
from pipelines import financials as F
from sources.vci_iq import VciIqError

QUARTERS = [(y, q) for y in (2024, 2025, 2026) for q in (1, 2, 3, 4)][:-1]  # 2024Q1 … 2026Q3


def _metrics():
    return {
        "INCOME_STATEMENT": [
            {"field": "isa3", "titleVi": "Doanh thu thuần", "titleEn": "Net sales", "level": 1, "parent": None},
            {"field": "isa16", "titleVi": "LN trước thuế", "titleEn": "Profit before tax", "level": 1},
            {"field": "isa16", "titleVi": "Trùng mã", "titleEn": "Duplicate", "level": 1},
            {"field": "isa22", "titleVi": "LNST cổ đông mẹ", "titleEn": "Parent profit", "level": 1},
            {"field": None, "titleVi": "Tiêu đề", "titleEn": "Header", "level": 1},
        ],
        "BALANCE_SHEET": [
            {"field": "bsa53", "titleVi": "Tổng tài sản", "titleEn": "Total assets", "level": 1},
            {"field": "bsa54", "titleVi": "Nợ phải trả", "titleEn": "Liabilities", "level": 1},
            {"field": "bsa78", "titleVi": "Vốn chủ sở hữu", "titleEn": "Equity", "level": 1},
            {"field": "bsa96", "titleVi": "Tổng nguồn vốn", "titleEn": "Total resources", "level": 1},
        ],
        "CASH_FLOW": [],
        "NOTE": [],
    }


def _row(y, q, **vals):
    end = F.period_end(y, None if q == 5 else q)
    pub = None if vals.pop("no_date", False) else f"{(pd.Timestamp(end) + pd.Timedelta(days=30)).date()}T00:00:00"
    return {
        "ticker": "AAA",
        "yearReport": y,
        "lengthReport": q,
        "publicDate": pub,
        "createDate": "2026-01-01T10:00:00",
        "updateDate": "2026-01-02T10:00:00",
        **vals,
    }


def payload(profit_growth=0.1, unbalanced=False, missing_date=None):
    """Công ty giả: doanh thu 1.000 tỷ/quý, lợi nhuận tăng `profit_growth` mỗi năm."""
    inc_q, bs_q, ratios = [], [], []
    for y, q in QUARTERS:
        profit = 100e9 * (1 + profit_growth) ** (y - 2024)
        extra = {"no_date": True} if (y, q) == missing_date else {}
        inc_q.append(_row(y, q, isa3=1000e9, isa16=profit * 1.25, isa22=profit, isb27=0.0, **extra))
        total = 5000e12 if unbalanced and (y, q) == (2025, 2) else 5000e9
        bs_q.append(_row(y, q, bsa53=total, bsa54=3000e9, bsa78=2000e9, bsa96=5000e9))
        ratios.append(
            {
                "year": str(y),
                "quarter": q,
                "ratioTTMId": 1,
                "organCode": "AAA",
                "roe": 0.2,
                "grossMargin": 0.3,
                "npl": 0.0,
                "numberOfSharesMktCap": 100e6,
                "car": None,
            }
        )
    inc_y = [_row(y, 5, isa3=4000e9, isa16=500e9, isa22=400e9) for y in (2024, 2025)]
    ratios += [{"year": "2025", "quarter": 5, "roe": 0.21, "numberOfSharesMktCap": 100e6}]
    return {
        "statements": {
            "INCOME_STATEMENT": {"years": inc_y, "quarters": inc_q},
            "BALANCE_SHEET": {"years": [], "quarters": bs_q},
            "CASH_FLOW": {"years": [], "quarters": []},
            "NOTE": {"years": [], "quarters": []},
        },
        "metrics": _metrics(),
        "ratios": ratios,
    }


class FakeClient:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def financials(self, symbol):
        self.calls.append(symbol)
        v = self.data.get(symbol)
        if isinstance(v, Exception):
            raise v
        return v


def test_items_table_drops_headers_and_duplicate_ids():
    items = F.items_table(_metrics())
    inc = items[items.report == "income_statement"]
    assert inc.item_id.tolist() == ["isa3", "isa16", "isa22"]
    assert inc.loc[inc.item_id == "isa16", "item"].item() == "LN trước thuế"


def test_company_type():
    assert F.company_type(_metrics()) == "general"
    assert F.company_type({"INCOME_STATEMENT": [{"field": "isb27"}, {"field": "isa22"}]}) == "bank"
    assert F.company_type({"INCOME_STATEMENT": [{"field": "iss115"}]}) == "securities"
    assert F.company_type({"INCOME_STATEMENT": [{"field": "isi64"}, {"field": "isb34"}]}) == "insurance"


def test_period_end():
    assert F.period_end(2026, 3) == date(2026, 9, 30)
    assert F.period_end(2024, 1) == date(2024, 3, 31)
    assert F.period_end(2025, None) == date(2025, 12, 31)


def test_build_splits_years_and_quarters_and_keeps_publish_date():
    frames, items, ctype = F.build(payload())
    q = frames[("income_statement", "quarter")]
    y = frames[("income_statement", "year")]
    assert len(q) == len(QUARTERS) and len(y) == 2
    assert list(q.columns[:7]) == ["year", "quarter", "period_end", *F._META_COLS]
    assert "quarter" not in y.columns
    last = q.iloc[-1]
    assert (last.year, last.quarter) == (2026, 3)
    assert last.published_date == pd.Timestamp("2026-10-30") and not last.published_estimated
    # isb27 = 0 ngoài bộ chỉ tiêu của doanh nghiệp thường → bỏ
    assert "isb27" not in q.columns and "isa22" in q.columns
    assert ctype == "general"
    assert F.latest_label(frames) == "Q3/2026"


def test_missing_publish_date_is_estimated_from_deadline():
    frames, *_ = F.build(payload(missing_date=(2025, 2)))
    q = frames[("income_statement", "quarter")]
    row = q[(q.year == 2025) & (q.quarter == 2)].iloc[0]
    assert row.published_estimated
    assert row.published_date == pd.Timestamp("2025-06-30") + pd.Timedelta(days=45)
    assert any("ước tính" in i for i in F.validate(frames))


def test_publish_date_before_period_end_is_not_trusted():
    p = payload()
    p["statements"]["INCOME_STATEMENT"]["quarters"][0]["publicDate"] = "2024-01-15T00:00:00"
    q = F.build(p)[0][("income_statement", "quarter")]
    assert q.iloc[0].published_estimated


def test_ratios_take_publish_date_from_statement_and_drop_empty_columns():
    frames, *_ = F.build(payload())
    rq, ry = frames[("ratio", "quarter")], frames[("ratio", "year")]
    assert len(rq) == len(QUARTERS) and len(ry) == 1
    assert "car" not in rq.columns and "ratioTTMId" not in rq.columns and "organCode" not in rq.columns
    assert rq.iloc[-1].published_date == pd.Timestamp("2026-10-30")
    # chỉ số năm 2025 lấy ngày công bố của BCTC năm 2025
    assert ry.iloc[0].published_date == pd.Timestamp("2026-01-30")


def test_validate_flags_unbalanced_sheet():
    frames, *_ = F.build(payload(unbalanced=True))
    assert any("tổng tài sản ≠ tổng nguồn vốn" in i for i in F.validate(frames))
    assert F.validate(F.build(payload())[0]) == []


def test_known_at_excludes_unpublished_periods():
    q = F.build(payload())[0][("income_statement", "quarter")]
    # Q3/2026 công bố 30/10/2026 → chưa dùng được trong ngày 30/10, dùng được từ 31/10
    assert q.pipe(F.known_at, date(2026, 10, 30)).iloc[-1].quarter == 2
    assert q.pipe(F.known_at, date(2026, 10, 31)).iloc[-1].quarter == 3


def test_update_writes_files_and_skips_unchanged(tmp_path):
    st = LocalStorage(tmp_path)
    now = datetime(2026, 12, 7, 10, tzinfo=TZ)
    client = FakeClient({"AAA": payload(), "ETF": None, "BAD": VciIqError("HTTP 400")})

    rep = F.update(["AAA", "ETF", "BAD"], client=client, storage=st, now=now)
    assert rep.updated == {"AAA": "Q3/2026"}
    assert rep.missing == ["ETF"] and list(rep.failed) == ["BAD"]
    assert st.exists(paths.financials_raw("AAA", date(2026, 12, 7)))
    assert st.exists(paths.financials_items("AAA"))
    for report in [*F.REPORTS.values(), F.RATIO]:
        for period in F.PERIODS:
            assert st.exists(paths.financials_processed(report, period, "AAA"))
    assert st.read_json(paths.financials_state("AAA"))["company_type"] == "general"
    q = F.load("income_statement", "quarter", "AAA", st)
    assert len(q) == len(QUARTERS)

    rep2 = F.update(["AAA"], client=FakeClient({"AAA": payload()}), storage=st, now=now)
    assert rep2.unchanged == ["AAA"] and not rep2.updated

    rep3 = F.update(["AAA"], client=FakeClient({"AAA": payload(0.2)}), storage=st, now=now)
    assert rep3.updated == {"AAA": "Q3/2026"}


def test_update_force_rewrites(tmp_path):
    st = LocalStorage(tmp_path)
    F.update(["AAA"], client=FakeClient({"AAA": payload()}), storage=st)
    rep = F.update(["AAA"], client=FakeClient({"AAA": payload()}), storage=st, force=True)
    assert "AAA" in rep.updated


@pytest.mark.parametrize("bad", ["x", "../etc"])
def test_paths_reject_bad_tickers(bad):
    with pytest.raises(ValueError):
        paths.financials_raw(bad, date(2026, 1, 1))
