from datetime import date

import pytest

from bot import formatting as f
from bot import wording
from bot.handlers import bctc
from bot.services import financials
from core.storage import LocalStorage
from pipelines import financials as F
from tests.pipelines.test_financials import FakeClient, payload


@pytest.fixture
def storage(tmp_path):
    st = LocalStorage(tmp_path)
    F.update(["AAA"], client=FakeClient({"AAA": payload(profit_growth=0.1)}), storage=st)
    return st


def test_snapshot_quarters_growth_and_ttm(storage):
    s = financials.snapshot("AAA", storage=storage, price=20_000, price_date=date(2026, 12, 5))
    assert s.label == "Q3/2026" and s.published == date(2026, 10, 30)
    assert [q.label for q in s.quarters] == ["Q3/2026", "Q2/2026", "Q1/2026", "Q4/2025"]
    assert s.quarters[0].profit_yoy == pytest.approx(10.0)
    assert s.quarters[0].revenue_yoy == pytest.approx(0.0)
    # 4 quý gần nhất: Q4/2025 (110 tỷ) + 3 quý 2026 (121 tỷ)
    assert s.profit_ttm == pytest.approx(110e9 + 3 * 121e9)
    assert s.revenue_ttm == pytest.approx(4000e9)
    assert s.equity == 2000e9
    assert s.ratios["roe"] == pytest.approx(20.0)
    assert "npl" not in s.ratios  # nguồn ghi 0 = không áp dụng
    # vốn hoá = 20.000 đ × 100 triệu cp = 2.000 tỷ
    assert s.pe == pytest.approx(2000e9 / s.profit_ttm)
    assert s.pb == pytest.approx(1.0)


def test_snapshot_none_without_data(tmp_path):
    assert financials.snapshot("ZZZ", storage=LocalStorage(tmp_path)) is None
    assert not financials.has_financials("bad ticker!", storage=LocalStorage(tmp_path))


def test_growth_skips_loss_base():
    assert financials._growth(10, -5) is None
    assert financials._growth(12, 10) == pytest.approx(20)


def test_bctc_text(storage):
    s = financials.snapshot("AAA", storage=storage, price=20_000, price_date=date(2026, 12, 5))
    text = bctc.bctc_text(s)
    assert "Q3/2026" in text and "30/10/2026" in text
    assert "Doanh thu thuần: 1,00 nghìn tỷ đồng (0,0%)" in text
    assert "Lợi nhuận: 121 tỷ đồng (+10,0%)" in text
    assert "ROE: <b>20,0%</b>" in text
    assert "P/E" in text and "20.000 đ ngày 05/12/2026" in text
    assert wording.DISCLAIMER in text
    assert wording.check(text) == []
    assert len(text) <= 4096


def test_bctc_text_without_price(storage):
    text = bctc.bctc_text(financials.snapshot("AAA", storage=storage))
    assert "P/E" not in text and "theo giá" not in text


def test_money_handles_losses():
    assert f.money(-1.2e9) == "-1,2 tỷ đồng"
    assert f.money(float("nan")) == "—"
