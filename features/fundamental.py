"""Số liệu cơ bản để định giá so với ngành — tính sẵn bằng task `build_fundamental` (sau `update_financials`).

    python -m features.fundamental             # mọi mã trong config/tickers.yaml
    python -m features.fundamental --ticker FPT VCB

Ghi features/fundamental/tickers.parquet, mỗi mã một dòng:
- `earnings`: lợi nhuận sau thuế của cổ đông công ty mẹ 4 quý gần nhất (mã chỉ có BCTC năm: năm gần nhất);
- `equity`: vốn chủ sở hữu kỳ gần nhất; `shares`: số cổ phiếu lưu hành;
- `eps`, `bvps`: lợi nhuận / giá trị sổ sách trên mỗi cổ phiếu (đồng).

P/E, P/B đổi theo giá mỗi ngày nên **không** lưu ở đây: task `build_market` lấy giá đóng cửa chia cho `eps`/`bvps`
rồi tính P/E, P/B trung vị của từng ngành.
"""

from __future__ import annotations

import argparse
import logging
import math
import sys
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from core import paths, tickers
from core.storage import Storage, get_storage
from pipelines import financials as F

log = logging.getLogger(__name__)

COLUMNS = ["ticker", "period", "annual", "earnings", "equity", "shares", "eps", "bvps"]


def _num(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


def ttm(q: pd.DataFrame, col: str) -> float | None:
    """Tổng 4 quý liên tiếp gần nhất (bảng đã sắp xếp theo year, quarter); None nếu thiếu quý."""
    if col not in q.columns or len(q) < 4:
        return None
    part = q.tail(4)
    idx = (part["year"] * 4 + part["quarter"]).tolist()
    if idx != list(range(idx[0], idx[0] + 4)) or part[col].isna().any():
        return None
    return float(part[col].sum())


def inputs(ticker: str, storage: Storage) -> dict | None:
    """Một dòng của bảng; None nếu mã chưa có BCTC."""
    for period in ("quarter", "year"):
        inc = F.load("income_statement", period, ticker, storage)
        if inc is not None and not inc.empty:
            break
    else:
        return None
    annual = period == "year"
    keys = ["year"] if annual else ["year", "quarter"]
    inc = inc.sort_values(keys).reset_index(drop=True)
    last = inc.iloc[-1]
    label = f"Năm {int(last['year'])}" if annual else f"Q{int(last['quarter'])}/{int(last['year'])}"
    earnings = _num(last.get(F.PARENT_PROFIT)) if annual else ttm(inc, F.PARENT_PROFIT)

    equity = shares = None
    bs = F.load("balance_sheet", period, ticker, storage)
    if bs is not None and not bs.empty:
        equity = _num(bs.sort_values(keys).iloc[-1].get(F.EQUITY))
    ratio = F.load(F.RATIO, period, ticker, storage)
    if ratio is not None and not ratio.empty:
        shares = _num(ratio.sort_values(keys).iloc[-1].get("numberOfSharesMktCap"))
    ok = shares is not None and shares > 0
    return {
        "ticker": ticker,
        "period": label,
        "annual": annual,
        "earnings": earnings,
        "equity": equity,
        "shares": shares,
        "eps": earnings / shares if ok and earnings is not None else None,
        "bvps": equity / shares if ok and equity is not None else None,
    }


def valuation(close: float | None, eps: float | None, bvps: float | None) -> tuple[float | None, float | None]:
    """(P/E, P/B); None khi lỗ / vốn âm / thiếu số liệu."""
    pe = close / eps if close and eps and eps > 0 else None
    pb = close / bvps if close and bvps and bvps > 0 else None
    return pe, pb


def build(storage: Storage | None = None, names: list[str] | None = None, write: bool = True) -> pd.DataFrame:
    storage = storage or get_storage()
    names = names or tickers.all_tickers()

    def one(t: str) -> dict | None:
        try:
            return inputs(t, storage)
        except Exception:
            log.warning("%s: không đọc được BCTC", t, exc_info=True)
            return None

    with ThreadPoolExecutor(8) as pool:
        rows = [r for r in pool.map(one, names) if r is not None]
    df = pd.DataFrame(rows, columns=COLUMNS)
    if write:
        storage.write_parquet(paths.FEATURES_FUNDAMENTAL, df)
    log.info("Số liệu cơ bản: %d/%d mã có BCTC, %d mã có EPS dương", len(df), len(names), int((df["eps"] > 0).sum()))
    return df


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticker", nargs="*", help="Chỉ in kết quả các mã này, không ghi bảng")
    args = ap.parse_args(argv)
    setup_logging(to_file=False)
    df = build(names=args.ticker, write=not args.ticker)
    if args.ticker:
        sys.stdout.write(df.to_string() + "\n")


if __name__ == "__main__":
    main()
