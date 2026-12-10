"""Pipeline giá ngày (ARCHITECTURE §4.1, PROJECT_PLAN GĐ1).

    python -m pipelines.prices --group VN30          # cập nhật VN30 (tải 45 ngày gần nhất)
    python -m pipelines.prices --ticker FPT VCB      # vài mã
    python -m pipelines.prices --group VN30 --full   # tải lại toàn bộ lịch sử từ 2010
    python -m pipelines.prices --group HOSE HNX UPCOM  # toàn thị trường (chỉ cổ phiếu)

Nguồn: Vietcap (giá **đã điều chỉnh**). Cách cập nhật:
1. Tải N ngày gần nhất, bỏ nến của phiên chưa kết thúc.
2. Lưu nguyên bản vào raw/prices/{TICKER}/{ngày tải}.parquet (bất biến).
3. So các phiên trùng với bản đã lưu: nếu giá lệch (có cổ tức/chia tách mới)
   → tải lại toàn bộ lịch sử của mã đó, vì toàn bộ giá cũ đã đổi.
4. Ghi processed/prices/{TICKER}.parquet: date, open, high, low, close, volume, value.
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

import pandas as pd

from core import calendar, paths
from core.storage import Storage, get_storage
from sources.vci import VciClient

log = logging.getLogger(__name__)

HISTORY_START = date(2010, 1, 1)
INCREMENTAL_DAYS = 45
RELIST_GAP_DAYS = 180  # khoảng trống dài hơn → coi phần trước là chứng khoán khác / trước niêm yết
ADJUST_TOLERANCE = 0.002  # lệch > 0,2% ở phiên trùng → coi là đã điều chỉnh lại lịch sử
DAY_FINAL_AT = time(15, 0)  # sau giờ này nến trong ngày mới được coi là chốt
COLUMNS = ["date", "open", "high", "low", "close", "volume", "value"]
CHUNK = 150  # số mã mỗi lô khi chạy nhiều mã — giới hạn RAM khi tải toàn bộ lịch sử
IO_WORKERS = 16  # đọc/ghi kho song song — quan trọng khi kho là MinIO (mỗi thao tác ~0,1–0,2 s)


@dataclass
class UpdateReport:
    updated: dict[str, int] = field(default_factory=dict)  # mã → số phiên mới
    refetched: list[str] = field(default_factory=list)  # mã phải tải lại toàn bộ do điều chỉnh
    missing: list[str] = field(default_factory=list)  # nguồn không trả dữ liệu
    problems: dict[str, list[str]] = field(default_factory=dict)

    def summary(self) -> str:
        new_rows = sum(self.updated.values())
        return (
            f"{len(self.updated)} mã, {new_rows:,} phiên mới; tải lại toàn bộ (điều chỉnh): "
            f"{len(self.refetched)}; không có dữ liệu: {len(self.missing)}; lỗi dữ liệu: {len(self.problems)}"
        )


def last_final_day(now: datetime | None = None) -> date:
    """Ngày gần nhất mà nến ngày đã chốt (hôm nay nếu đã qua 15:00 của ngày giao dịch)."""
    now = calendar.to_vn(now) if now else calendar.now()
    today = now.date()
    if calendar.is_trading_day(today) and now.time() >= DAY_FINAL_AT:
        return today
    return calendar.prev_trading_day(today)


def clean(df: pd.DataFrame, final_day: date, value_mode: str = "estimate", trim_leading: bool = False) -> pd.DataFrame:
    """Chuẩn hoá một mã.

    - Bỏ phiên chưa chốt, bỏ trùng ngày, sắp xếp.
    - `trim_leading` (chỉ khi có toàn bộ lịch sử): bỏ nến khối lượng 0 ở đầu chuỗi
      (giá tham chiếu trước khi niêm yết), và bỏ mọi thứ trước khoảng trống > RELIST_GAP_DAYS
      (dữ liệu trước niêm yết / mã cũ bị dùng lại, ví dụ VHM 2011–2017).
    - Sửa high/low cho bao được open/close (lỗi lẻ tẻ của nguồn).
    - `value` (đồng): nguồn trả đơn vị lẫn lộn và trống trước 2022, nên
      * cổ phiếu (`estimate`): ước tính = close × volume (giá điều chỉnh — đúng cho giai đoạn gần);
      * chỉ số (`normalize`): đổi đơn vị triệu đồng → đồng khi giá bình quân/cổ phiếu < 100.
    """
    out = df[COLUMNS].copy()
    out["date"] = pd.to_datetime(out["date"]).dt.normalize()
    out = out[out["date"] <= pd.Timestamp(final_day)]
    out = out.drop_duplicates("date", keep="last").sort_values("date").reset_index(drop=True)

    if trim_leading and len(out):
        gaps = out["date"].diff().dt.days
        long_gaps = gaps[gaps > RELIST_GAP_DAYS]
        if len(long_gaps):
            cut = long_gaps.index[-1]
            log.info(
                "Bỏ %d phiên trước khoảng trống %d ngày (từ %s)",
                cut,
                int(long_gaps.iloc[-1]),
                out.loc[cut, "date"].date(),
            )
            out = out.loc[cut:].reset_index(drop=True)
        traded = out["volume"].fillna(0) > 0
        if traded.any():
            out = out.loc[traded.idxmax() :].reset_index(drop=True)

    # Giá <= 0 là lỗi nguồn (vd. QNS 23/07/2018 close=0) → coi như thiếu.
    # Thiếu close thì bỏ cả phiên (không bịa giá); thiếu open/high/low thì lấy theo close.
    px = ["open", "high", "low", "close"]
    out[px] = out[px].where(out[px] > 0)
    bad = out["close"].isna()
    if bad.any():
        log.info("Bỏ %d phiên không có giá đóng cửa hợp lệ: %s", int(bad.sum()), _dates(out.loc[bad, "date"]))
        out = out[~bad].reset_index(drop=True)
    for c in ("open", "high", "low"):
        out[c] = out[c].fillna(out["close"])

    ohlc = out[px]
    out["high"], out["low"] = ohlc.max(axis=1), ohlc.min(axis=1)

    if value_mode == "estimate":
        out["value"] = out["close"] * out["volume"]
    elif value_mode == "normalize":
        avg = out["value"] / out["volume"].where(out["volume"] > 0)
        out.loc[avg < 100, "value"] = out["value"] * 1e6
    return out


def _dates(s: pd.Series, n: int = 5) -> str:
    d = [x.date().isoformat() for x in s.head(n)]
    return ", ".join(d) + (" …" if len(s) > n else "")


def count_hl_fixes(df: pd.DataFrame) -> int:
    """Số phiên mà nguồn trả high/low không bao được open/close."""
    hi = df[["open", "close"]].max(axis=1) > df["high"] + 1e-6
    lo = df[["open", "close"]].min(axis=1) < df["low"] - 1e-6
    return int((hi | lo).sum())


def validate(df: pd.DataFrame, only: pd.Series | None = None) -> list[str]:
    """Kiểm tra chất lượng — trả về danh sách vấn đề (rỗng = ổn).

    `only`: chỉ báo vấn đề ở các dòng này (vd. phiên vừa tải về). Vấn đề cũ trong lịch sử đã có ở
    reports/data_quality — báo lại mỗi ngày chỉ làm ngập tin admin. Bước nhảy vẫn so với phiên có giao dịch liền
    trước, kể cả khi phiên đó là phiên cũ.
    """
    issues = []
    if df.empty:
        return issues
    sel = pd.Series(True, index=df.index) if only is None else only.reindex(df.index, fill_value=False)
    if not sel.any():
        return issues
    px = df.loc[sel, ["open", "high", "low", "close"]]
    if (px <= 0).any().any() or px.isna().any().any():
        issues.append("giá <= 0 hoặc thiếu")
    bad_hl = (df["high"] < df[["open", "close", "low"]].max(axis=1) - 1e-6) | (
        df["low"] > df[["open", "close", "high"]].min(axis=1) + 1e-6
    )
    if (bad_hl & sel).any():
        issues.append(f"{int((bad_hl & sel).sum())} phiên có high/low không khớp open/close")
    if ((df["volume"] < 0) & sel).any():
        issues.append("khối lượng âm")
    # Chỉ xét phiên có giao dịch: mã thanh khoản thấp có nhiều nến KL=0 với giá tham chiếu lệch,
    # không phải lỗi dữ liệu (xem reports/data_quality).
    traded = df.loc[df["volume"] > 0, "close"]
    big = (traded.pct_change().abs() > 0.5) & sel.loc[traded.index]
    if big.any():
        issues.append(f"{int(big.sum())} phiên có giao dịch biến động > 50% (cần kiểm tra)")
    return issues


def needs_full_refetch(old: pd.DataFrame, new: pd.DataFrame, tol: float = ADJUST_TOLERANCE) -> bool:
    """True nếu giá các phiên trùng nhau lệch — dấu hiệu nguồn đã điều chỉnh lại lịch sử."""
    if old.empty or new.empty:
        return False
    m = old[["date", "close"]].merge(new[["date", "close"]], on="date", suffixes=("_old", "_new"))
    if m.empty:
        # Không có phiên trùng: bản cũ quá cũ → tải lại toàn bộ cho chắc.
        return True
    rel = (m["close_new"] / m["close_old"] - 1).abs()
    return bool((rel > tol).any())


def merge(old: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    if old.empty:
        return new.reset_index(drop=True)
    out = pd.concat([old, new], ignore_index=True)
    return out.drop_duplicates("date", keep="last").sort_values("date").reset_index(drop=True)


def _load(storage: Storage, key: str) -> pd.DataFrame:
    if not storage.exists(key):
        return pd.DataFrame(columns=COLUMNS)
    return storage.read_parquet(key)


def update(
    tickers: Iterable[str],
    *,
    full: bool = False,
    client: VciClient | None = None,
    storage: Storage | None = None,
    now: datetime | None = None,
    key_fn=paths.price_processed,
    raw_fn=paths.price_raw,
    value_mode: str = "estimate",
) -> UpdateReport:
    """Cập nhật giá cho danh sách mã (cũng dùng cho chỉ số qua `key_fn`/`raw_fn`)."""
    storage = storage or get_storage()
    own_client = client is None
    client = client or VciClient()
    tickers = list(dict.fromkeys(tickers))
    final_day = last_final_day(now)
    fetch_day = (calendar.to_vn(now) if now else calendar.now()).date()
    report = UpdateReport()

    try:
        with ThreadPoolExecutor(IO_WORKERS) as pool:
            existing = dict(zip(tickers, pool.map(lambda t: _load(storage, key_fn(t)), tickers), strict=True))
        full_set = [t for t in tickers if full or existing[t].empty]
        inc_set = [t for t in tickers if t not in full_set]

        fetched: dict[str, pd.DataFrame] = {}
        if inc_set:
            start = final_day - timedelta(days=INCREMENTAL_DAYS)
            df = client.ohlcv(inc_set, start, final_day)
            for t, g in df.groupby("symbol"):
                fetched[str(t)] = g
            redo = []
            for t in inc_set:
                if t not in fetched:
                    continue
                if needs_full_refetch(existing[t], clean(fetched[t], final_day, value_mode)):
                    redo.append(t)
            if redo:
                log.info("Phát hiện điều chỉnh giá, tải lại toàn bộ: %s", ", ".join(redo))
                report.refetched = redo
                full_set += redo

        if full_set:
            df = client.ohlcv(full_set, HISTORY_START, final_day)
            for t, g in df.groupby("symbol"):
                fetched[str(t)] = g

        report.missing = [t for t in tickers if t not in fetched]

        def process(t: str) -> tuple[str, int, list[str]]:
            raw = fetched[t].drop(columns="symbol").reset_index(drop=True)
            storage.write_parquet(raw_fn(t, fetch_day), raw)
            fixes = count_hl_fixes(raw)
            if fixes:
                log.info("%s: sửa high/low cho %d phiên", t, fixes)
            is_full = t in full_set  # bản tải toàn bộ thay hẳn bản cũ, không gộp
            new = clean(raw, final_day, value_mode, trim_leading=is_full)
            merged = new if is_full else merge(existing[t], new)
            storage.write_parquet(key_fn(t), merged)
            fresh = ~merged["date"].isin(existing[t]["date"])
            return t, int(fresh.sum()), validate(merged, only=fresh)

        with ThreadPoolExecutor(IO_WORKERS) as pool:
            for t, new_rows, issues in pool.map(process, [t for t in tickers if t in fetched]):
                report.updated[t] = new_rows
                if issues:
                    report.problems[t] = issues
                    log.warning("%s: %s", t, "; ".join(issues))
    finally:
        if own_client:
            client.close()
    return report


def resolve_tickers(groups: list[str] | None, tickers: list[str] | None, client: VciClient) -> list[str]:
    from pipelines import symbols

    out: list[str] = []
    for group in groups or []:
        if group.upper() == symbols.DELISTED:  # mã đã huỷ niêm yết (Vietcap: chỉ từ 2022)
            out += symbols.delisted(client.all_symbols())
            continue
        # Theo sàn: chỉ lấy cổ phiếu (mã 3 ký tự), bỏ ETF/quỹ như E1VFVN30, FUEVFVND
        out += [t for t in client.group(group) if len(t) == 3]
    if tickers:
        out += [t.strip().upper() for t in tickers]
    if not out:
        raise SystemExit("Cần --group hoặc --ticker")
    return list(dict.fromkeys(out))


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--group", nargs="*", help="Nhóm mã: VN30, VN100, HOSE, HNX, UPCOM, DELISTED (nhiều nhóm được)")
    ap.add_argument("--ticker", nargs="*", help="Danh sách mã")
    ap.add_argument("--full", action="store_true", help="Tải lại toàn bộ lịch sử")
    args = ap.parse_args(argv)

    setup_logging(to_file=False)
    with VciClient() as client:
        tickers = resolve_tickers(args.group, args.ticker, client)
        log.info("Cập nhật giá %d mã (full=%s)", len(tickers), args.full)
        rep = UpdateReport()
        for i in range(0, len(tickers), CHUNK):
            part = update(tickers[i : i + CHUNK], full=args.full, client=client)
            rep.updated |= part.updated
            rep.refetched += part.refetched
            rep.missing += part.missing
            rep.problems |= part.problems
            log.info("Lô %d/%d: %s", i // CHUNK + 1, -(-len(tickers) // CHUNK), part.summary())
    log.info("Xong: %s", rep.summary())
    if rep.missing:
        log.info("Không có dữ liệu: %s", ", ".join(rep.missing))


if __name__ == "__main__":
    main()
