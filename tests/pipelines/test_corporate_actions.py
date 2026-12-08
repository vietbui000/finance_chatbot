import httpx
import pandas as pd
import pytest

from core import paths
from core.storage import LocalStorage
from pipelines import corporate_actions as CA
from sources.vci_iq import BASE_URL, VciIqClient, VciIqError


def ev(eid, code, title, ex=None, value=None, ratio=None, display=None):
    return {
        "id": eid,
        "eventCode": code,
        "eventTitleVi": title,
        "exrightDate": ex,
        "displayDate1": display or ex,
        "publicDate": None,
        "recordDate": None,
        "valuePerShare": value,
        "exerciseRatio": ratio,
    }


EVENTS = [
    ev("1", "DIV", "Trả cổ tức bằng tiền mặt - Đợt 1 2025 - 1,000 VND", "2025-06-12T00:00:00", 1000.0, 0.1),
    ev("2", "ISS", "Phát hành cổ phiếu - Cổ phiếu thưởng tỉ lệ 15.0%", "2025-07-21T00:00:00", None, 0.15),
    ev("3", "ISS", "Phát hành cổ phiếu - Trả Cổ tức bằng Cổ phiếu tỉ lệ 10.0%", "2024-05-07T00:00:00", None, 0.1),
    ev("4", "ISS", "Phát hành cổ phiếu - Quyền mua CP cho Cổ đông hiện hữu tỉ lệ 20.0%", "2025-12-08", None, 0.2),
    ev("5", "ISS", "Phát hành cổ phiếu - Phát hành cho CBCNV tỉ lệ 0.5%", "2025-05-07T00:00:00", None, 0.005),
    ev("6", "ISS", "Phát hành cổ phiếu - Phát hành riêng lẻ", "2020-01-01T00:00:00", None, 0.0),
    ev("7", "MOVE", "VIX - Chính thức niêm yết trên sàn HOSE", display="2021-01-08T00:00:00"),
    ev("8", "SUSP", "VIX - Hủy niêm yết trên sàn HNX", display="2020-12-29T00:00:00"),
]


def test_build_classifies_and_normalizes():
    df = CA.build(EVENTS, {"4": 15_000.0}).set_index("event_id")
    assert df.loc["1", "kind"] == CA.CASH_DIVIDEND and df.loc["1", "cash"] == 1000 and df.loc["1", "ratio"] == 0
    assert df.loc["2", "kind"] == CA.BONUS and df.loc["2", "ratio"] == 0.15
    assert df.loc["3", "kind"] == CA.STOCK_DIVIDEND
    assert df.loc["4", "kind"] == CA.RIGHTS and df.loc["4", "rights_price"] == 15_000
    assert df.loc["5", "kind"] == CA.ESOP
    assert df.loc["6", "kind"] == CA.OTHER_ISSUE
    assert df.loc["7", "kind"] == CA.MOVE and df.loc["7", "exchange"] == "HOSE"
    assert df.loc["7", "ex_date"] == pd.Timestamp("2021-01-08")  # ngày hiệu lực, không có GDKHQ
    assert df.loc["8", "kind"] == CA.DELISTING and df.loc["8", "exchange"] == "HNX"
    assert pd.isna(df.loc["1", "exchange"])


def test_rights_price_from_detail():
    assert CA.rights_price({"issueVolumn": 918857914.0, "totalValue": 11026294968000.0}) == pytest.approx(12_000)
    assert CA.rights_price({"issueVolumn": 0, "totalValue": 1}) is None
    assert CA.rights_price(None) is None


class FakeIq:
    def __init__(self, events, fail=None):
        self._events, self.fail, self.detail_calls, self.calls = events, fail or {}, [], []

    def events(self, ticker, codes=()):
        self.calls.append(ticker)
        if ticker in self.fail:
            raise VciIqError(self.fail[ticker])
        return self._events.get(ticker, [])

    def event_detail(self, eid):
        self.detail_calls.append(eid)
        return {"issueVolumn": 100.0, "totalValue": 1_500_000.0}

    def close(self):
        pass


def test_update_writes_and_reuses_known_rights_price(tmp_path):
    st = LocalStorage(tmp_path)
    fake = FakeIq({"AAA": EVENTS})
    rep = CA.update(["AAA"], client=fake, storage=st)
    assert rep.updated == {"AAA": len(EVENTS)}
    assert fake.detail_calls == ["4"]
    assert st.exists(paths.corporate_actions("AAA"))
    assert list(st.list("raw/corporate_actions/AAA/"))

    fake.detail_calls.clear()
    rep = CA.update(["AAA"], client=fake, storage=st)
    assert rep.unchanged == ["AAA"]
    assert fake.detail_calls == []  # giá quyền mua đã biết → không gọi chi tiết nữa


def test_update_stops_when_source_blocks(tmp_path):
    fake = FakeIq({}, fail={"BBB": "GET events → HTTP 418: "})
    rep = CA.update(["AAA", "BBB", "CCC", "DDD"], client=fake, storage=LocalStorage(tmp_path))
    assert fake.calls == ["AAA", "BBB"]  # không gọi tiếp sau khi bị chặn
    assert rep.not_fetched == ["BBB", "CCC", "DDD"]


def test_update_stops_after_consecutive_failures(tmp_path):
    fail = {t: "thất bại sau 3 lần — lỗi mạng: timeout" for t in ["AA1", "AA2", "AA3", "AA4"]}
    fake = FakeIq({}, fail=fail)
    rep = CA.update(["AA1", "AA2", "AA3", "AA4", "AA5"], client=fake, storage=LocalStorage(tmp_path))
    assert fake.calls == ["AA1", "AA2", "AA3"]
    assert rep.not_fetched == ["AA4", "AA5"]


def test_iq_client_events_paginates():
    pages = {"0": ([{"id": "a"}], False), "1": ([{"id": "b"}], True)}
    seen = []

    def handler(req):
        p = req.url.params
        seen.append((p["page"], p["eventCode"], p["fromDate"]))
        content, last = pages[p["page"]]
        return httpx.Response(200, json={"successful": True, "data": {"content": content, "last": last}})

    client = VciIqClient(httpx.Client(base_url=BASE_URL, transport=httpx.MockTransport(handler)), min_interval=0)
    assert [e["id"] for e in client.events("FPT")] == ["a", "b"]
    assert seen[0] == ("0", "DIV,ISS", "20000101")


@pytest.mark.parametrize(
    ("title", "exchange"),
    [
        ("MCH - Chuyển sàn từ UPCoM sang HOSE", "HOSE"),
        ("SHB - Chuyển giao dịch cổ phiếu niêm yết sang sàn HOSE", "HOSE"),
        ("SHB - Ngày GDCC trên HNX để chuyển giao dịch cổ phiếu niêm yết sang HOSE", "HOSE"),
        ("MCH - Hủy đăng ký giao dịch cổ phiếu trên sàn UPCOM", "UPCOM"),
        ("VIX - Chính thức niêm yết trên sàn HSX", "HOSE"),
        ("Niêm yết mới", None),
    ],
)
def test_exchange_in_title(title, exchange):
    assert CA.exchange_in(title) == exchange


def test_pending_skips_tickers_already_fetched(tmp_path):
    st = LocalStorage(tmp_path)
    CA.update(["AAA"], client=FakeIq({"AAA": EVENTS}), storage=st)
    CA.update(["BBB"], client=FakeIq({}), storage=st)  # mã không có sự kiện nào vẫn tính là đã xong
    assert CA.pending(["AAA", "BBB", "CCC", "AAA"], st) == ["CCC"]
