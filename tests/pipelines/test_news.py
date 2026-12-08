import json
from datetime import date, datetime

import pandas as pd

from core import paths
from core.calendar import TZ
from core.storage import LocalStorage
from pipelines import news

NOW = datetime(2026, 12, 7, 16, 0, tzinfo=TZ)


def item(nid, title="FPT: Nghị quyết HĐQT", pub="05/12/2026 17:26:00", upd=None, content="<p>Nội dung</p>"):
    return {
        "newId": nid,
        "symbol": "FPT",
        "title": title,
        "shortContent": title,
        "fullContent": content,
        "newsSource": "HOSE",
        "sourceCode": "hose",
        "newsSourceLink": "https://www.hsx.vn/x",
        "categoryCode": "instr",
        "createDate": pub,
        "updateDate": upd or pub,
        "publicDate": pub,
    }


class FakeSsi:
    def __init__(self, items):
        self.items, self.calls = items, []

    def company_news(self, symbol, start, end):
        self.calls.append((symbol, start, end))
        return self.items.get(symbol, [])

    def close(self): ...


def test_html_to_text_and_pdf_links():
    h = (
        "<p>Công ty&nbsp;thông báo:</p><table><tr><td>Mã</td><td>FPT</td></tr></table>"
        '<p><a href="http://x.vn/a/TB%20GD.PDF">Tải</a> <a href="https://y.vn/b.pdf?v=1">b</a>'
        ' <a href="http://x.vn/a/TB%20GD.PDF">lặp</a></p>'
    )
    assert news.html_to_text(h).splitlines()[:2] == ["Công ty thông báo:", "Mã | FPT"]
    assert news.pdf_links(h) == ["http://x.vn/a/TB%20GD.PDF", "https://y.vn/b.pdf"]
    assert news.html_to_text(None) == ""


def test_normalize_parses_vn_time_and_fields():
    df = news.normalize([item(1, content='<a href="http://x/f.pdf">f</a>')], "FPT", "ssi", NOW)
    r = df.iloc[0]
    assert r.news_id == "1" and r.ticker == "FPT" and r.source == "HOSE"
    assert r.published_at == pd.Timestamp("2026-12-05 17:26", tz=TZ)
    assert r.pdf_url == "http://x/f.pdf" and list(r.pdf_urls) == ["http://x/f.pdf"]
    assert r.received_at == pd.Timestamp(NOW)


def test_dedup_by_id_and_by_title_time_keeps_latest_update():
    items = [
        item(1, upd="05/12/2026 18:00:00", content="cũ"),
        item(1, upd="06/12/2026 09:00:00", content="mới"),  # cùng id, bản sửa sau
        item(2, title="FPT:  nghị quyết   HĐQT"),  # id khác nhưng cùng tiêu đề + giờ
        item(3, title="FPT: Tin khác"),
    ]
    out = news.dedup(news.normalize(items, "FPT", "ssi", NOW))
    assert "3" in set(out["news_id"])
    assert len(out) == 2


def test_update_incremental_from_last_news(tmp_path):
    st = LocalStorage(tmp_path)
    old = news.normalize([item(1, pub="01/12/2026 09:00:00")], "FPT", "ssi_legacy", None)
    st.write_parquet(paths.news_processed("FPT"), old)
    ssi = FakeSsi({"FPT": [item(1, pub="01/12/2026 09:00:00"), item(2, title="FPT: mới", pub="06/12/2026 10:00:00")]})

    rep = news.update(["FPT"], client=ssi, storage=st, now=NOW)
    assert ssi.calls == [("FPT", date(2026, 11, 24), date(2026, 12, 7))]  # tin cuối − 7 ngày
    assert rep.added == {"FPT": 1} and rep.fetched == 2
    out = st.read_parquet(paths.news_processed("FPT"))
    assert out["news_id"].tolist() == ["1", "2"]
    assert json.loads(st.read_bytes(paths.news_raw("ssi", "FPT", date(2026, 12, 7))))[1]["newId"] == 2


def test_update_new_ticker_starts_2019_and_reports_errors(tmp_path):
    class Broken(FakeSsi):
        def company_news(self, symbol, start, end):
            if symbol == "BAD":
                raise RuntimeError("HTTP 400")
            return super().company_news(symbol, start, end)

    ssi = Broken({})
    rep = news.update(["VCB", "BAD"], client=ssi, storage=LocalStorage(tmp_path), now=NOW)
    assert ssi.calls[0][1] == news.NEWS_START
    assert "BAD" in rep.failed and rep.added == {"VCB": 0}


def test_import_legacy_reads_shared_bucket_and_keeps_archive(tmp_path):
    src, dst = LocalStorage(tmp_path / "shared"), LocalStorage(tmp_path / "bot")
    src.write_bytes("raw/ssi/FPT/FPT_historical.json", json.dumps([item(1), item(1), item(2, "FPT: khác")]).encode())
    src.write_bytes("raw/ssi/FPT/notes.txt", b"bo qua")
    rep = news.import_legacy(src, dst)
    assert rep.tickers == 1 and rep.fetched == 3 and rep.added == {"FPT": 2} and not rep.failed
    assert dst.exists(paths.news_raw_archive("ssi_legacy", "FPT"))
    assert set(dst.read_parquet(paths.news_processed("FPT"))["content_source"]) == {"ssi_legacy"}
    assert list(src.list("raw/ssi/")) == ["raw/ssi/FPT/FPT_historical.json", "raw/ssi/FPT/notes.txt"]  # không sửa nguồn


def test_news_are_classified_on_normalize():
    df = news.normalize([item(1, title="FPT: Báo cáo tài chính quý 3/2026"), item(2, title="")], "FPT", "ssi", NOW)
    assert df["news_type"].tolist() == ["earnings", "auto"]
    assert df["news_group"].tolist() == ["important", "auto"]


def test_merge_classifies_old_files_without_type_columns(tmp_path):
    st = LocalStorage(tmp_path)
    old = news.normalize([item(1, title="FPT: Nghị quyết HĐQT", pub="01/12/2026 09:00:00")], "FPT", "ssi", None)
    st.write_parquet(paths.news_processed("FPT"), old.drop(columns=["news_type", "news_group"]))  # tin lưu trước đây
    news.update(["FPT"], client=FakeSsi({"FPT": [item(2, title="FPT: Thay đổi nhân sự")]}), storage=st, now=NOW)
    out = st.read_parquet(paths.news_processed("FPT"))
    assert out["news_type"].tolist() == ["board", "personnel"]


def test_reclassify_rewrites_stored_news(tmp_path):
    st = LocalStorage(tmp_path)
    df = news.normalize(
        [item(1, title="FPT: Đính chính BCTC quý 3"), item(2, title="FPT: Thay đổi nhân sự")], "FPT", "ssi", NOW
    )
    df["news_type"] = "other"  # phân loại cũ, trước khi sửa từ khoá
    st.write_parquet(paths.news_processed("FPT"), df)
    counts = news.reclassify(storage=st)
    assert counts.to_dict() == {"admin": 1, "personnel": 1}
    assert st.read_parquet(paths.news_processed("FPT"))["news_type"].tolist() == ["admin", "personnel"]
