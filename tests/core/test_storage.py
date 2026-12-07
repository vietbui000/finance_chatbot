import pandas as pd
import pytest

from core import paths
from core.storage import LocalStorage, get_storage


@pytest.fixture
def st(tmp_path):
    return LocalStorage(tmp_path / "store")


def test_parquet_roundtrip(st):
    df = pd.DataFrame({"date": pd.to_datetime(["2024-01-02", "2024-01-03"]), "close": [95.1, 96.0]})
    key = paths.price_processed("FPT")
    st.write_parquet(key, df)
    assert st.exists(key)
    pd.testing.assert_frame_equal(st.read_parquet(key), df)


def test_json_roundtrip_keeps_vietnamese(st):
    st.write_json("meta/x.json", {"tieu_de": "Kết quả kinh doanh"})
    assert st.read_json("meta/x.json") == {"tieu_de": "Kết quả kinh doanh"}
    assert "Kết quả".encode() in st.read_bytes("meta/x.json")


def test_overwrite_leaves_no_temp_files(st, tmp_path):
    for i in range(3):
        st.write_bytes("a/b.bin", bytes([i]))
    assert st.read_bytes("a/b.bin") == b"\x02"
    assert [p.name for p in (tmp_path / "store" / "a").iterdir()] == ["b.bin"]


def test_list_by_prefix(st):
    for k in ["processed/prices/FPT.parquet", "processed/prices/VNM.parquet", "processed/news/FPT.parquet"]:
        st.write_bytes(k, b"x")
    assert list(st.list("processed/prices/")) == ["processed/prices/FPT.parquet", "processed/prices/VNM.parquet"]
    assert len(list(st.list("processed/"))) == 3
    assert list(st.list("nothing/")) == []


def test_delete_and_missing(st):
    st.write_bytes("x.bin", b"1")
    st.delete("x.bin")
    assert not st.exists("x.bin")
    st.delete("x.bin")  # không lỗi khi xoá file không tồn tại
    with pytest.raises(FileNotFoundError):
        st.read_bytes("x.bin")


@pytest.mark.parametrize("bad", ["../escape", "/abs", "a\\b", ""])
def test_rejects_unsafe_keys(st, bad):
    with pytest.raises(ValueError):
        st.write_bytes(bad, b"x")


def test_get_storage_defaults_to_local_data_dir(tmp_path):
    st = get_storage.__wrapped__()
    assert isinstance(st, LocalStorage)
    assert st.root == (tmp_path / "data").resolve()
