"""Danh mục cổ phiếu, kể cả mã đã huỷ niêm yết (ARCHITECTURE §4.4, PROJECT_PLAN GĐ1).

    python -m pipelines.symbols                       # cập nhật processed/reference/symbols.parquet
    python -m pipelines.prices --group DELISTED --full     # tải giá mã đã huỷ niêm yết
    python -m pipelines.corporate_actions --group DELISTED  # sự kiện quyền + giá gốc của chúng

Thiếu mã đã huỷ niêm yết thì kết quả kiểm tra mô hình đẹp giả (chỉ còn mã "sống sót").
Nguồn: danh sách mã của Vietcap (`price/symbols/getAll`), board DELISTED.

**Giới hạn đã biết (dò 08/12/2026):** Vietcap chỉ giữ mã huỷ niêm yết **từ 2022** (242 mã,
207 mã có giá) — mã rời sàn 2010–2021 không còn trong danh sách lẫn API giá (đã dò mọi mã
3 chữ cái). Kiểm tra mô hình trước 2022 vẫn lệch theo mã sống sót → cần nguồn khác (HOSE/HNX).

Kết quả processed/reference/symbols.parquet — mỗi dòng một mã:
    symbol, exchange (HOSE/HNX/UPCOM, trống nếu đã huỷ), listed, name, short_name, icb_code2,
    first_date, last_date, sessions (từ processed/prices — trống nếu chưa tải giá)
Danh sách mã tại ngày D (không lệch theo mã sống sót): first_date ≤ D ≤ last_date.
"""

from __future__ import annotations

import argparse
import logging
import re
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from core import paths
from core.storage import Storage, get_storage

log = logging.getLogger(__name__)

DELISTED = "DELISTED"
BOARDS = {"HSX": "HOSE", "HNX": "HNX", "UPCOM": "UPCOM"}
_STOCK = re.compile(r"^[A-Z0-9]{3}$")  # cổ phiếu: 3 ký tự (bỏ ETF, chứng quyền, trái phiếu)
IO_WORKERS = 16
COLUMNS = [
    "symbol",
    "exchange",
    "listed",
    "name",
    "short_name",
    "icb_code2",
    "first_date",
    "last_date",
    "sessions",
]


def stocks(all_symbols: pd.DataFrame) -> pd.DataFrame:
    """Lọc cổ phiếu (đang niêm yết + đã huỷ) từ danh sách mã của Vietcap."""
    df = all_symbols[(all_symbols["type"] == "STOCK") & all_symbols["symbol"].astype(str).str.match(_STOCK)]
    df = df[df["board"].isin([*BOARDS, DELISTED])].copy()
    df["listed"] = df["board"] != DELISTED
    df["exchange"] = df["board"].map(BOARDS)  # đã huỷ → NaN (sàn cũ suy từ sự kiện quyền)
    return df.drop_duplicates("symbol").sort_values("symbol").reset_index(drop=True)


def delisted(all_symbols: pd.DataFrame) -> list[str]:
    s = stocks(all_symbols)
    return s.loc[~s["listed"], "symbol"].tolist()


def price_span(storage: Storage, ticker: str) -> tuple[pd.Timestamp | None, pd.Timestamp | None, int]:
    key = paths.price_processed(ticker)
    if not storage.exists(key):
        return None, None, 0
    d = storage.read_parquet(key, columns=["date"])["date"]
    return (d.min(), d.max(), len(d)) if len(d) else (None, None, 0)


def build(all_symbols: pd.DataFrame, storage: Storage) -> pd.DataFrame:
    df = stocks(all_symbols)
    with ThreadPoolExecutor(IO_WORKERS) as pool:
        spans = list(pool.map(lambda t: price_span(storage, t), df["symbol"]))
    df["first_date"] = pd.to_datetime([s[0] for s in spans])
    df["last_date"] = pd.to_datetime([s[1] for s in spans])
    df["sessions"] = [s[2] for s in spans]
    return df[COLUMNS]


def update(client, storage: Storage | None = None) -> pd.DataFrame:
    storage = storage or get_storage()
    df = build(client.all_symbols(), storage)
    storage.write_parquet(paths.SYMBOLS, df)
    return df


def load(storage: Storage | None = None) -> pd.DataFrame:
    return (storage or get_storage()).read_parquet(paths.SYMBOLS)


def universe(day: pd.Timestamp | str, symbols: pd.DataFrame) -> list[str]:
    """Mã có giao dịch quanh ngày `day` — gồm cả mã sau này bị huỷ niêm yết."""
    d = pd.Timestamp(day)
    m = (symbols["first_date"] <= d) & (symbols["last_date"] >= d)
    return symbols.loc[m, "symbol"].tolist()


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging
    from sources.vci import VciClient

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args(argv)
    setup_logging(to_file=False)
    with VciClient() as client:
        df = update(client)
    gone = df[~df["listed"]]
    log.info(
        "Danh mục: %d cổ phiếu, %d đang niêm yết, %d đã huỷ (%d có giá, phiên cuối %s → %s)",
        len(df),
        int(df["listed"].sum()),
        len(gone),
        int((gone["sessions"] > 0).sum()),
        gone["last_date"].min().date() if gone["last_date"].notna().any() else "—",
        gone["last_date"].max().date() if gone["last_date"].notna().any() else "—",
    )
    missing = gone.loc[gone["sessions"] == 0, "symbol"].tolist()
    if missing:
        log.info("Mã đã huỷ chưa có giá (%d): %s", len(missing), ", ".join(missing))


if __name__ == "__main__":
    main()
