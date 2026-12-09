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


class _Obj:
    def __init__(self, name: str) -> None:
        self.object_name = name


class _Resp:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self) -> bytes:
        return self._data

    def close(self) -> None: ...

    def release_conn(self) -> None: ...


class FakeMinio:
    """Đủ dùng cho MinioStorage: lưu object trong dict {(bucket, name): bytes}."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(self, bucket, name, data, length):
        self.objects[(bucket, name)] = data.read()

    def get_object(self, bucket, name):
        return _Resp(self.objects[(bucket, name)])

    def stat_object(self, bucket, name):
        from minio.error import S3Error

        if (bucket, name) not in self.objects:
            raise S3Error(None, "NoSuchKey", "missing", name, "req", "host")

    def list_objects(self, bucket, prefix="", recursive=True):
        return [_Obj(n) for b, n in sorted(self.objects) if b == bucket and n.startswith(prefix)]

    def remove_object(self, bucket, name):
        self.objects.pop((bucket, name), None)


def test_minio_prefix_isolates_shared_bucket():
    from core.storage import MinioStorage

    client = FakeMinio()
    client.objects[("project3", "processed/prices/master_prices.parquet")] = b"old"  # dữ liệu cũ của nhóm
    st = MinioStorage(client, "project3", "/finance_bot/")

    st.write_bytes("processed/prices/FPT.parquet", b"new")
    assert ("project3", "finance_bot/processed/prices/FPT.parquet") in client.objects
    assert st.read_bytes("processed/prices/FPT.parquet") == b"new"
    assert st.exists("processed/prices/FPT.parquet")
    assert not st.exists("processed/prices/master_prices.parquet")
    assert list(st.list("processed/prices/")) == ["processed/prices/FPT.parquet"]  # không thấy dữ liệu cũ
    st.delete("processed/prices/FPT.parquet")
    assert client.objects == {("project3", "processed/prices/master_prices.parquet"): b"old"}


def test_minio_read_retries_broken_body(monkeypatch):
    import pytest
    from urllib3.exceptions import ReadTimeoutError

    from core import storage as S

    monkeypatch.setattr(S.time, "sleep", lambda s: None)

    class Flaky(_Resp):
        fails = 0

        def read(self) -> bytes:
            if Flaky.fails < 2:
                Flaky.fails += 1
                raise ReadTimeoutError(None, None, "Read timed out.")
            return super().read()

    client = FakeMinio()
    client.objects[("b", "k")] = b"ok"
    client.get_object = lambda bucket, name: Flaky(client.objects[(bucket, name)])
    st = S.MinioStorage(client, "b")
    assert st.read_bytes("k") == b"ok" and Flaky.fails == 2  # đứt 2 lần, lần 3 đọc được

    Flaky.fails = -10  # đứt mãi → hết lượt thì ném lỗi
    with pytest.raises(ReadTimeoutError):
        st.read_bytes("k")


def test_minio_prefix_rejects_traversal():
    import pytest

    from core.storage import MinioStorage

    with pytest.raises(ValueError):
        MinioStorage(FakeMinio(), "project3", "../other")
