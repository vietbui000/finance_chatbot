"""Danh mục mã và ngành, đọc từ `config/tickers.yaml`.

Định dạng file: khoá `exchanges` (danh sách sàn) và mỗi khoá còn lại là tên ngành → danh sách mã.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

from core.config import ROOT_DIR

TICKERS_FILE = ROOT_DIR / "config" / "tickers.yaml"
_RESERVED = {"exchanges"}


@lru_cache(maxsize=4)
def load_sectors(path: Path = TICKERS_FILE) -> dict[str, str]:
    """{mã: ngành}. Báo lỗi nếu một mã nằm ở hai ngành."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    out: dict[str, str] = {}
    for sector, tickers in data.items():
        if sector in _RESERVED:
            continue
        for t in tickers or []:
            t = str(t).strip().upper()
            if t in out and out[t] != sector:
                raise ValueError(f"Mã {t} nằm ở hai ngành: {out[t]!r} và {sector!r}")
            out[t] = sector
    return out


def all_tickers() -> list[str]:
    return sorted(load_sectors())


def sectors() -> list[str]:
    return sorted(set(load_sectors().values()))


def tickers_in(sector: str) -> list[str]:
    return sorted(t for t, s in load_sectors().items() if s == sector)


def normalize(ticker: str) -> str:
    return ticker.strip().upper()


def is_valid(ticker: str) -> bool:
    return normalize(ticker) in load_sectors()


def sector_of(ticker: str) -> str | None:
    return load_sectors().get(normalize(ticker))
