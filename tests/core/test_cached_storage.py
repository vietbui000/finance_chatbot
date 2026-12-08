import pandas as pd
import pytest

from core.storage import CachedStorage, LocalStorage


class CountingStorage(LocalStorage):
    def __init__(self, root):
        super().__init__(root)
        self.reads = 0
        self.exists_calls = 0

    def read_bytes(self, key):
        self.reads += 1
        return super().read_bytes(key)

    def exists(self, key):
        self.exists_calls += 1
        return super().exists(key)


@pytest.fixture
def inner(tmp_path):
    return CountingStorage(tmp_path)


def test_second_read_served_from_memory(inner):
    inner.write_bytes("a/x.bin", b"hello")
    st = CachedStorage(inner)
    assert st.read_bytes("a/x.bin") == b"hello"
    assert st.read_bytes("a/x.bin") == b"hello"
    assert inner.reads == 1
    assert (st.hits, st.misses) == (1, 1)


def test_parquet_reads_give_independent_frames(inner):
    st = CachedStorage(inner)
    inner.write_parquet("p.parquet", pd.DataFrame({"close": [1.0, 2.0]}))
    df = st.read_parquet("p.parquet")
    df.loc[0, "close"] = 99.0  # bot sửa DataFrame không được làm bẩn bộ nhớ đệm
    assert st.read_parquet("p.parquet")["close"].tolist() == [1.0, 2.0]
    assert inner.reads == 1


def test_expires_after_ttl(inner, monkeypatch):
    import core.storage as mod

    now = [1000.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: now[0])
    inner.write_bytes("k", b"v1")
    st = CachedStorage(inner, ttl=600)
    st.read_bytes("k")
    inner.write_bytes("k", b"v2")  # pipeline ghi thẳng vào kho gốc
    now[0] += 599
    assert st.read_bytes("k") == b"v1"
    now[0] += 2
    assert st.read_bytes("k") == b"v2"


def test_exists_cached_including_missing(inner):
    st = CachedStorage(inner)
    assert st.exists("nope") is False
    assert st.exists("nope") is False
    assert inner.exists_calls == 1


def test_write_through_invalidates(inner):
    st = CachedStorage(inner)
    assert not st.exists("k")
    st.write_bytes("k", b"v1")
    assert st.exists("k")
    assert st.read_bytes("k") == b"v1"
    st.write_bytes("k", b"v2")
    assert st.read_bytes("k") == b"v2"
    st.delete("k")
    assert not st.exists("k")


def test_memory_limit_evicts_least_recently_used(inner):
    for k in "abc":
        inner.write_bytes(k, b"x" * 40)
    st = CachedStorage(inner, max_bytes=100)
    st.read_bytes("a")
    st.read_bytes("b")
    st.read_bytes("a")  # a vừa dùng → b bị bỏ khi thêm c
    st.read_bytes("c")
    assert st.cached_bytes == 80
    inner.reads = 0
    st.read_bytes("a")
    st.read_bytes("c")
    assert inner.reads == 0
    st.read_bytes("b")
    assert inner.reads == 1


def test_oversized_object_not_cached(inner):
    inner.write_bytes("big", b"x" * 200)
    st = CachedStorage(inner, max_bytes=100)
    st.read_bytes("big")
    st.read_bytes("big")
    assert inner.reads == 2
    assert st.cached_bytes == 0


def test_list_passes_through(inner):
    st = CachedStorage(inner)
    inner.write_bytes("p/a", b"1")
    assert list(st.list("p/")) == ["p/a"]
    inner.write_bytes("p/b", b"2")
    assert list(st.list("p/")) == ["p/a", "p/b"]
