"""Độ lớn sự kiện (ml/event/magnitude.py) và mẫu kiểm tra phân loại tin (pipelines/news_audit.py)."""

import numpy as np
import pandas as pd
import pytest

from core import paths
from core.storage import LocalStorage
from ml.event import magnitude as MG
from pipelines import news_audit as NA


@pytest.mark.parametrize(
    "title,want",
    [
        ("SRA: Công ty cổ phần Kingphar Việt Nam đã mua: 1.900.000 CP", ("buy", "done", 1_900_000)),
        ("DWC: Quỹ Đầu tư cơ hội PVI đã bán 2,5 triệu CP", ("sell", "done", 2_500_000)),
        ("PGC: Phó TGĐ đăng ký bán 34.084 cổ phiếu", ("sell", "registered", 34_084)),
        ("Chủ tịch HĐQT của Nhựa Đông Á đăng ký mua 5 triệu cổ phiếu DAG", ("buy", "registered", 5_000_000)),
        ("VNF: CTCP Transimex - người có liên quan - đã mua 0 CP", ("buy", "zero", 0)),
        ("KHD: Báo cáo thay đổi sở hữu của Cổ đông lớn", (None, None, None)),
        ("X: đăng ký mua và bán 1.000 CP", (None, None, None)),
        (None, (None, None, None)),
    ],
)
def test_parse_insider(title, want):
    assert MG.parse_insider(title) == want


def test_earnings_growth_needs_same_quarter_last_year():
    ends = pd.to_datetime(["2023-03-31", "2023-06-30", "2023-09-30", "2023-12-31", "2024-03-31", "2024-09-30"])
    pit = pd.DataFrame(
        {
            "ticker": "AAA",
            "year": ends.year,
            "quarter": ends.quarter,
            "period_end": ends,
            "published_date": ends + pd.Timedelta(days=30),
            "ttm_profit": [100.0, 110, 120, -10, 150, 200],
            "sue": [np.nan, np.nan, np.nan, np.nan, 1.5, 0.3],
        }
    )
    e = MG.earnings_events(pit)
    assert e["period"].tolist()[4] == "2024Q1" and e["growth"].iloc[4] == pytest.approx(0.5)
    assert pd.isna(e["growth"].iloc[5])  # thiếu quý 2/2024 → quý trước 4 dòng không phải cùng kỳ
    assert e["growth"].iloc[:4].isna().all() and e["sue"].iloc[4] == 1.5


def test_corporate_events_yield_and_discount(tmp_path):
    st = LocalStorage(tmp_path)
    st.write_parquet(
        paths.price_unadjusted("AAA"),
        pd.DataFrame(
            {"date": pd.to_datetime(["2024-05-02", "2024-05-03", "2024-05-06"]), "close": [20000.0, 25000, 30000]}
        ),
    )
    ca = pd.DataFrame(
        {
            "ticker": "AAA",
            "kind": ["cash_dividend", "rights", "listing", "bonus"],
            "public_date": pd.to_datetime(["2024-05-06", "2024-05-06", "2024-05-06", "2024-05-01"]),
            "ratio": [0.0, 0.5, 0.0, 0.2],
            "cash": [1500.0, 0, 0, 0],
            "rights_price": [np.nan, 10000.0, np.nan, np.nan],
            "title": "x",
        }
    )
    ev = MG.corporate_events(ca, st)
    assert ev["kind"].tolist() == ["cash_dividend", "rights", "bonus"]  # listing không phải sự kiện có độ lớn
    assert ev["yield"].iloc[0] == pytest.approx(1500 / 25000)  # giá gốc phiên **trước** ngày công bố
    assert ev["discount"].iloc[1] == pytest.approx(1 - 10000 / 25000)
    assert pd.isna(ev["ratio"].iloc[0]) and ev["ratio"].iloc[1] == 0.5
    assert pd.isna(ev["price_before"].iloc[2])  # không có giá trước 01/05


def test_naive_vn():
    aware = pd.Series(pd.to_datetime(["2024-05-06 03:00"]).tz_localize("UTC"))
    assert MG.naive_vn(aware).iloc[0] == pd.Timestamp("2024-05-06 10:00")
    assert MG.naive_vn(pd.Series(pd.to_datetime(["2024-05-06"]))).iloc[0] == pd.Timestamp("2024-05-06")


def test_audit_allocation_and_score(tmp_path):
    counts = pd.Series({"admin": 10_000, "agm": 5_000, "earnings": 2_000, "mna": 30, "legal": 3})
    a = NA.allocate(counts, total=60, minimum=8)
    assert a.sum() == 60 and a["legal"] == 3 and a["mna"] >= 8 and a["admin"] > a["agm"] > a["earnings"]

    news = pd.DataFrame(
        {
            "news_id": [str(i) for i in range(40)],
            "ticker": "AAA",
            "title": [f"tin {i}" for i in range(40)],
            "source": "HNX",
            "published_at": pd.Timestamp("2024-05-06 10:00", tz="Asia/Ho_Chi_Minh"),
            "news_type": ["admin"] * 30 + ["earnings"] * 10,
        }
    )
    s = NA.draw(news, seed=1, total=20)
    assert len(s) == 20 and set(s["loai_bot"]) == {"admin", "earnings"} and (s["loai_dung"] == "").all()
    path = NA.write_xlsx(s, tmp_path / "m.xlsx")
    back = pd.read_excel(path, sheet_name="Mẫu", dtype=str)
    n_e = int((back["loai_bot"] == "earnings").sum())
    back.loc[back["loai_bot"] == "earnings", "loai_dung"] = ["other"] + [None] * (n_e - 1)  # 1 tin earnings sai
    per, overall, wrong = NA.score(back, news["news_type"].value_counts())
    assert per.loc["admin", "ty_le"] == 1.0 and per.loc["earnings", "ty_le"] == pytest.approx(1 - 1 / n_e)
    assert overall == pytest.approx(0.75 * 1 + 0.25 * (1 - 1 / n_e))  # trọng số theo tỉ lệ thật 30/40, 10/40
    assert wrong["true"].tolist() == ["other"]
    back.loc[0, "loai_dung"] = "khong_co"
    with pytest.raises(ValueError):
        NA.score(back, news["news_type"].value_counts())
