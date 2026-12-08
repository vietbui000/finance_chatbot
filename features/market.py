"""Ảnh chụp toàn thị trường cuối ngày — tính sẵn bằng task `build_market` để bot đọc nhanh.

    python -m features.market            # đọc giá mọi mã trong config/tickers.yaml, ghi 3 bảng dưới

- features/market/daily.parquet (FEATURES_MARKET): mỗi phiên một dòng — VN-Index, MA50, MA200, dao động 20 phiên,
  độ rộng (% mã trên MA50), trạng thái thị trường (ml/regime.py).
- features/market/tickers.parquet: mỗi mã một dòng ở phiên gần nhất — lợi suất 1/3/6 tháng, vị trí so với MA,
  GTGD TB 20 phiên, dao động, **thứ hạng lợi suất 3 tháng** (mạnh hơn bao nhiêu % số mã), ngành.
- Dấu hiệu thống kê (đã kiểm chứng ở `ml/research`, GĐ 7): `vol60`, `max_ret_1m`, `value_surge`, `dist_52w_high`,
  `ep` và `bad_pct_<chỉ số>` = mã xấu hơn bao nhiêu % số mã cùng nhóm (0–100, cao = xấu) — chỉ tính cho mã còn
  giao dịch và GTGD TB 20 phiên ≥ SIGNAL_MIN_VALUE (đúng nhóm mã đã nghiên cứu); `signal_universe` đánh dấu nhóm này.
- Xếp hạng bản 0 (`ml/ranking.py`, /xephang): `score_v0` (0–100) và `score_rank` (1 = cao nhất) trong cùng nhóm.
- features/market/sectors.parquet: mỗi ngành — lợi suất 3 tháng trung vị, % mã trên MA50, xếp hạng ngành,
  P/E và P/B trung vị (cần bảng features/fundamental.py; mã lỗ / vốn âm không tính; ngành < 3 mã → trống).

Chỉ xếp hạng mã còn giao dịch (phiên cuối cách phiên cuối của VN-Index ≤ STALE_SESSIONS) và đủ 63 phiên.
"""

from __future__ import annotations

import argparse
import logging
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from core import paths, tickers
from core.storage import Storage, get_storage
from features import fundamental
from ml import ranking, regime

log = logging.getLogger(__name__)

INDEX = "VNINDEX"
BREADTH_YEARS = 4  # độ rộng thị trường tính cho chừng này năm gần nhất
STALE_SESSIONS = 5
MIN_SESSIONS = 63
MIN_SECTOR_VALUATION = 3  # cần ≥ 3 mã có P/E dương để tính trung vị ngành
PERIODS = {"ret_1m": 21, "ret_3m": 63, "ret_6m": 126}
SIGNAL_MIN_VALUE = 5e9  # nhóm mã đã nghiên cứu (ml/research: GTGD TB 20 phiên ≥ 5 tỷ)
# chỉ số → True nếu giá trị cao là xấu (theo ml/research/factors.py)
SIGNAL_METRICS = {"vol60": True, "max_ret_1m": True, "value_surge": True, "dist_52w_high": False, "ep": False}


def _ret(close: pd.Series, n: int) -> float:
    return float(close.iloc[-1] / close.iloc[-1 - n] - 1) * 100 if len(close) > n else np.nan


def ticker_features(t: str, df: pd.DataFrame, since: pd.Timestamp) -> tuple[dict, pd.Series]:
    """(dòng ảnh chụp của mã, chuỗi 0/1 "trên MA50" theo ngày từ `since`)."""
    df = df.sort_values("date")
    close = df.set_index(pd.to_datetime(df["date"]))["close"].astype(float)
    ma50, ma200 = close.rolling(50).mean(), close.rolling(200).mean()
    row = {
        "ticker": t,
        "sector": tickers.sector_of(t),
        "date": close.index[-1],
        "sessions": len(close),
        "close": float(close.iloc[-1]),
        "ret_1d": _ret(close, 1),
        **{k: _ret(close, n) for k, n in PERIODS.items()},
        "above_ma50": bool(close.iloc[-1] > ma50.iloc[-1]) if not np.isnan(ma50.iloc[-1]) else None,
        "above_ma200": bool(close.iloc[-1] > ma200.iloc[-1]) if not np.isnan(ma200.iloc[-1]) else None,
        "ma50_above_ma200": bool(ma50.iloc[-1] > ma200.iloc[-1]) if not np.isnan(ma200.iloc[-1]) else None,
        "avg_value_20": float(df["value"].tail(20).mean()) if "value" in df else np.nan,
        "vol20": float(close.pct_change().tail(20).std() * 100),
        **signal_metrics(close, df["value"] if "value" in df else None),
    }
    above = (close > ma50).where(ma50.notna())
    return row, above[above.index >= since]


def signal_metrics(close: pd.Series, value: pd.Series | None) -> dict:
    """Chỉ số của các dấu hiệu thống kê ở phiên cuối — cùng định nghĩa với ml/research/factors.py."""
    r = close.pct_change()
    out = {
        "vol60": float(r.tail(60).std()) if r.tail(60).notna().sum() >= 48 else np.nan,
        "max_ret_1m": float(r.tail(21).max()) if r.tail(21).notna().sum() >= 15 else np.nan,
        "dist_52w_high": float(close.iloc[-1] / close.tail(252).max()) if len(close) >= 200 else np.nan,
        "value_surge": np.nan,
    }
    if value is not None and len(value) >= 120:
        v = value.astype(float).reset_index(drop=True)
        base = v.tail(120).mean()
        out["value_surge"] = float(v.tail(20).mean() / base) if base > 0 else np.nan
    return out


def add_signals(snap: pd.DataFrame, min_value: float = SIGNAL_MIN_VALUE) -> pd.DataFrame:
    """Thêm `signal_universe` và `bad_pct_<chỉ số>` (0–100: xấu hơn bao nhiêu % số mã trong nhóm)."""
    snap = snap.copy()
    uni = snap["active"].astype(bool) & (snap["avg_value_20"] >= min_value)
    snap["signal_universe"] = uni
    for col, high_bad in SIGNAL_METRICS.items():
        snap[f"bad_pct_{col}"] = np.nan
        if col not in snap:
            continue
        v = snap.loc[uni, col]
        ok = v.notna()
        if ok.sum() >= 30:  # như nghiên cứu: cần ≥ 30 mã để chia nhóm
            x = v[ok] if high_bad else -v[ok]
            snap.loc[x.index, f"bad_pct_{col}"] = (x.rank(pct=True, method="average") * 100).round(1)
    return snap


def market_table(index_df: pd.DataFrame, breadth: pd.Series) -> pd.DataFrame:
    idx = index_df.sort_values("date")
    close = idx.set_index(pd.to_datetime(idx["date"]))["close"].astype(float)
    out = pd.DataFrame(
        {
            "close": close,
            "ma50": close.rolling(50).mean(),
            "ma200": close.rolling(200).mean(),
            "vol20": close.pct_change().rolling(20).std() * 100,
        }
    )
    out["breadth"] = breadth.reindex(out.index)
    out = regime.annotate(out)
    return out.rename_axis("date").reset_index()


def rank_tickers(snap: pd.DataFrame, last_date: pd.Timestamp, index_dates: pd.DatetimeIndex) -> pd.DataFrame:
    """Thêm cột active, rank_3m (0–100: mạnh hơn bao nhiêu % số mã còn giao dịch)."""
    recent = index_dates[index_dates <= last_date][-STALE_SESSIONS:]
    snap = snap.copy()
    snap["active"] = snap["date"].isin(recent) & (snap["sessions"] >= MIN_SESSIONS)
    act = snap["active"] & snap["ret_3m"].notna()
    snap["rank_3m"] = np.nan
    snap.loc[act, "rank_3m"] = (snap.loc[act, "ret_3m"].rank(pct=True, method="average") * 100).round(1)
    return snap


def add_valuation(snap: pd.DataFrame, fund: pd.DataFrame | None) -> pd.DataFrame:
    """Thêm cột pe, pb (giá đóng cửa / EPS, BVPS của features/fundamental)."""
    snap = snap.copy()
    snap["pe"] = snap["pb"] = snap["ep"] = np.nan
    if fund is None or fund.empty:
        return snap
    f = fund.set_index("ticker")[["eps", "bvps"]]
    m = snap.join(f, on="ticker")
    snap["ep"] = (m["eps"] / m["close"]).where(m["close"] > 0)  # lỗ → âm (xếp cuối, như ml/research)
    vals = [fundamental.valuation(c, e, b) for c, e, b in zip(m["close"], m["eps"], m["bvps"], strict=True)]
    snap["pe"] = [np.nan if v[0] is None else v[0] for v in vals]
    snap["pb"] = [np.nan if v[1] is None else v[1] for v in vals]
    return snap


def _median(s: pd.Series) -> float:
    s = s.dropna()
    return float(s.median()) if len(s) >= MIN_SECTOR_VALUATION else np.nan


def sector_table(snap: pd.DataFrame) -> pd.DataFrame:
    a = snap[snap["active"] & snap["sector"].notna()]
    if "pe" not in a:
        a = a.assign(pe=np.nan, pb=np.nan)
    g = a.groupby("sector")
    out = pd.DataFrame(
        {
            "n": g.size(),
            "ret_3m_median": g["ret_3m"].median(),
            "pct_above_ma50": g["above_ma50"].apply(lambda s: s.dropna().astype(bool).mean() * 100),
            "pe_median": g["pe"].apply(_median),
            "pb_median": g["pb"].apply(_median),
        }
    ).reset_index()
    out["rank"] = out["ret_3m_median"].rank(ascending=False, method="min").astype("Int64")
    return out.sort_values("rank").reset_index(drop=True)


def build(storage: Storage | None = None, names: list[str] | None = None) -> dict[str, pd.DataFrame]:
    storage = storage or get_storage()
    index_df = storage.read_parquet(paths.index_processed(INDEX))
    index_dates = pd.DatetimeIndex(pd.to_datetime(index_df["date"])).sort_values()
    last = index_dates[-1]
    since = last - pd.DateOffset(years=BREADTH_YEARS)
    names = names or tickers.all_tickers()

    def one(t: str):
        key = paths.price_processed(t)
        if not storage.exists(key):
            return None
        df = storage.read_parquet(key, columns=["date", "close", "value"])
        return ticker_features(t, df, since) if len(df) >= 2 else None

    with ThreadPoolExecutor(16) as pool:
        res = [r for r in pool.map(one, names) if r is not None]
    snap = rank_tickers(pd.DataFrame([r for r, _ in res]), last, index_dates)
    fund = storage.read_parquet(paths.FEATURES_FUNDAMENTAL) if storage.exists(paths.FEATURES_FUNDAMENTAL) else None
    snap = ranking.add_score(add_signals(add_valuation(snap, fund)))
    ranking.record(snap, last, storage)
    above = pd.concat([s.rename(r["ticker"]) for r, s in res], axis=1) if res else pd.DataFrame()
    # Mã không giao dịch trong phiên (ít thanh khoản, chưa cập nhật giá) giữ trạng thái phiên trước, tối đa
    # STALE_SESSIONS phiên — nếu không, độ rộng chỉ đếm mã có giao dịch hôm đó và lệch về mã thanh khoản cao.
    above = above.reindex(index_dates[index_dates >= since]).astype("float").ffill(limit=STALE_SESSIONS)
    counted = above.notna().sum(axis=1)
    breadth = (above.sum(axis=1) / counted * 100).where(counted >= 50)  # cần ≥ 50 mã có MA50
    market = market_table(index_df, breadth)
    sectors = sector_table(snap)
    storage.write_parquet(paths.FEATURES_MARKET, market)
    storage.write_parquet(paths.FEATURES_TICKERS, snap)
    storage.write_parquet(paths.FEATURES_SECTORS, sectors)
    log.info(
        "Thị trường %s: %s (%s); %d mã, %d còn giao dịch; độ rộng %.0f%%",
        last.date(),
        market["regime"].iloc[-1],
        market["regime_reason"].iloc[-1],
        len(snap),
        int(snap["active"].sum()),
        market["breadth"].iloc[-1] if pd.notna(market["breadth"].iloc[-1]) else float("nan"),
    )
    return {"market": market, "tickers": snap, "sectors": sectors}


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticker", nargs="*", help="Chỉ các mã này (để thử)")
    args = ap.parse_args(argv)
    setup_logging(to_file=False)
    build(names=args.ticker)


if __name__ == "__main__":
    main()
