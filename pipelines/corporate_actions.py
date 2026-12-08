"""Pipeline sự kiện quyền (ARCHITECTURE §4.1, PROJECT_PLAN GĐ1).

    python -m pipelines.corporate_actions --group VN30          # tải sự kiện + dựng lại giá gốc
    python -m pipelines.corporate_actions --group HOSE HNX UPCOM
    python -m pipelines.corporate_actions --ticker FPT --rebuild-only   # chỉ dựng lại giá gốc
    python -m pipelines.corporate_actions --group HOSE HNX UPCOM --resume  # chạy tiếp lượt bị dừng

Nguồn: Vietcap IQ (`events`), lịch sử từ ~2007. Mỗi mã:
1. Tải mọi sự kiện cổ tức tiền (DIV) và phát hành cổ phiếu (ISS).
2. Đợt quyền mua: lấy giá phát hành từ trang chi tiết (danh sách không có). Giá đã biết
   từ lần trước thì dùng lại, không gọi thêm.
3. Lưu bản gốc vào raw/corporate_actions/{MÃ}/{ngày}.json.gz khi nội dung đổi; ghi
   processed/corporate_actions/{MÃ}.parquet (mỗi dòng một sự kiện).
4. Dựng lại giá gốc (`pipelines.unadjusted`).

Gọi nguồn tuần tự, ≥ 1 giây/request: gọi dồn dập bị chặn IP (07/12/2026).
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import logging
import re
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd

from core import calendar, paths
from core.storage import Storage, get_storage
from sources.vci_iq import VciIqClient, VciIqError

log = logging.getLogger(__name__)

MIN_INTERVAL = 2.0  # giây giữa hai request tới Vietcap IQ
BLOCKED_STATUS = ("HTTP 418", "HTTP 429", "HTTP 403")  # nguồn chặn → dừng cả lượt, không gọi tiếp
MAX_CONSECUTIVE_FAILURES = 3  # bị chặn kiểu treo kết nối (timeout) cũng dừng

# Loại sự kiện. Chỉ ADJUSTING làm thay đổi giá tham chiếu ngày GDKHQ.
CASH_DIVIDEND = "cash_dividend"
STOCK_DIVIDEND = "stock_dividend"
BONUS = "bonus"
RIGHTS = "rights"
ESOP = "esop"
OTHER_ISSUE = "other_issue"
LISTING = "listing"  # niêm yết mới (NLIS)
MOVE = "move"  # chuyển sàn (MOVE) — `exchange` là sàn mới
DELISTING = "delisting"  # huỷ niêm yết (SUSP) — `exchange` là sàn bị huỷ
ADJUSTING = {CASH_DIVIDEND, STOCK_DIVIDEND, BONUS, RIGHTS}
EVENT_CODES = ("DIV", "ISS", "MOVE", "NLIS", "SUSP")
_EXCHANGE_RE = re.compile(r"\b(HOSE|HSX|HNX|UPCOM)\b", re.IGNORECASE)
_TO_EXCHANGE_RE = re.compile(r"\bsang\s+(?:sàn\s+)?(HOSE|HSX|HNX|UPCOM)\b", re.IGNORECASE)

COLUMNS = [
    "event_id",
    "ex_date",
    "record_date",
    "public_date",
    "kind",
    "ratio",  # cổ phiếu mới / cổ phiếu cũ (cổ tức cổ phiếu, thưởng, quyền mua)
    "cash",  # đồng / cổ phiếu (cổ tức tiền)
    "rights_price",  # đồng / cổ phiếu (giá phát hành quyền mua)
    "exchange",  # sàn nêu trong sự kiện niêm yết / chuyển sàn / huỷ niêm yết
    "title",
]


def classify(e: dict) -> str:
    title = (e.get("eventTitleVi") or "").lower()
    code = e.get("eventCode")
    if code in ("MOVE", "NLIS", "SUSP"):
        return {"MOVE": MOVE, "NLIS": LISTING, "SUSP": DELISTING}[code]
    if code == "DIV":
        return CASH_DIVIDEND
    if "cổ tức bằng cổ phiếu" in title:
        return STOCK_DIVIDEND
    if "thưởng" in title:
        return BONUS
    if "quyền mua" in title or e.get("issueMethodCode") == "Rights":
        return RIGHTS
    if "cbcnv" in title or "esop" in title:
        return ESOP
    return OTHER_ISSUE


def exchange_in(title: str) -> str | None:
    """Sàn nêu trong tiêu đề. "Chuyển sàn từ UPCoM sang HOSE" → HOSE (sàn sau "sang")."""
    title = title or ""
    target = _TO_EXCHANGE_RE.search(title)
    m = target or _EXCHANGE_RE.search(title)
    if not m:
        return None
    ex = m.group(1).upper()
    return "HOSE" if ex == "HSX" else ex


def _day(x: object) -> pd.Timestamp:
    return pd.to_datetime(str(x)[:10]) if x else pd.NaT


def rights_price(detail: dict | None) -> float | None:
    if not detail:
        return None
    vol, total = detail.get("issueVolumn"), detail.get("totalValue")
    if not vol or not total or vol <= 0:
        return None
    return float(total) / float(vol)


def build(events: list[dict], prices: dict[str, float | None]) -> pd.DataFrame:
    """Chuẩn hoá danh sách sự kiện → bảng, mới nhất cuối cùng."""
    rows = []
    for e in events:
        kind = classify(e)
        ratio = float(e.get("exerciseRatio") or 0.0)
        listing = kind in (LISTING, MOVE, DELISTING)
        # Sự kiện niêm yết không có ngày GDKHQ: dùng ngày hiệu lực hiển thị trên Vietcap.
        ex_date = _day(e.get("exrightDate")) if not listing else _day(e.get("displayDate1") or e.get("publicDate"))
        rows.append(
            {
                "event_id": str(e.get("id")),
                "ex_date": ex_date,
                "record_date": _day(e.get("recordDate")),
                "public_date": _day(e.get("publicDate")),
                "kind": kind,
                "ratio": ratio if kind in {STOCK_DIVIDEND, BONUS, RIGHTS, ESOP} else 0.0,
                "cash": float(e.get("valuePerShare") or 0.0) if kind == CASH_DIVIDEND else 0.0,
                "rights_price": prices.get(str(e.get("id"))) if kind == RIGHTS else None,
                "exchange": exchange_in(e.get("eventTitleVi") or "") if listing else None,
                "title": e.get("eventTitleVi") or "",
            }
        )
    df = pd.DataFrame(rows, columns=COLUMNS)
    df["rights_price"] = df["rights_price"].astype("float64")
    df = df.drop_duplicates("event_id")
    return df.sort_values(["ex_date", "event_id"], na_position="first").reset_index(drop=True)


def load(ticker: str, storage: Storage | None = None) -> pd.DataFrame | None:
    storage = storage or get_storage()
    key = paths.corporate_actions(ticker)
    return storage.read_parquet(key) if storage.exists(key) else None


def fetch(ticker: str, client: VciIqClient, known: pd.DataFrame | None) -> tuple[list[dict], dict[str, float | None]]:
    """Tải sự kiện + giá phát hành của các đợt quyền mua (chỉ gọi chi tiết khi chưa biết giá)."""
    events = client.events(ticker, codes=EVENT_CODES)
    have: dict[str, float] = {}
    if known is not None and not known.empty:
        k = known[known["rights_price"].notna()]
        have = dict(zip(k["event_id"], k["rights_price"].astype(float), strict=True))
    prices: dict[str, float | None] = {}
    for e in events:
        eid = str(e.get("id"))
        if classify(e) == RIGHTS and float(e.get("exerciseRatio") or 0) > 0:
            prices[eid] = have[eid] if eid in have else rights_price(client.event_detail(eid))
    return events, prices


@dataclass
class UpdateReport:
    updated: dict[str, int] = field(default_factory=dict)  # mã → số sự kiện
    unchanged: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    not_fetched: list[str] = field(default_factory=list)  # chưa tải vì nguồn chặn
    no_rights_price: dict[str, list[str]] = field(default_factory=dict)

    def summary(self) -> str:
        return (
            f"cập nhật {len(self.updated)} mã, không đổi {len(self.unchanged)}, lỗi {len(self.failed)}, "
            f"thiếu giá quyền mua {len(self.no_rights_price)}"
            + (f"; NGUỒN CHẶN — chưa tải {len(self.not_fetched)} mã" if self.not_fetched else "")
        )


def update(
    tickers: Iterable[str],
    *,
    client: VciIqClient | None = None,
    storage: Storage | None = None,
    now: datetime | None = None,
) -> UpdateReport:
    storage = storage or get_storage()
    own_client = client is None
    client = client or VciIqClient(min_interval=MIN_INTERVAL)
    fetch_day = (calendar.to_vn(now) if now else calendar.now()).date()
    report = UpdateReport()
    try:
        todo = list(dict.fromkeys(tickers))
        streak = 0
        for i, t in enumerate(todo):
            known = load(t, storage)
            try:
                events, prices = fetch(t, client, known)
            except VciIqError as e:
                if any(code in str(e) for code in BLOCKED_STATUS):
                    log.error("Vietcap IQ chặn request (%s) — dừng, chạy lại sau", e)
                    report.not_fetched = todo[i:]
                    break
                log.warning("%s: %s", t, e)
                report.failed[t] = str(e)
                streak += 1
                if streak >= MAX_CONSECUTIVE_FAILURES:
                    log.error("%d mã lỗi liên tiếp — có thể nguồn đang chặn; dừng, chạy lại sau", streak)
                    report.not_fetched = todo[i + 1 :]
                    break
                continue
            streak = 0
            df = build(events, prices)
            no_price = (df["kind"] == RIGHTS) & (df["ratio"] > 0) & df["rights_price"].isna() & df["ex_date"].notna()
            if no_price.any():
                report.no_rights_price[t] = [str(d.date()) for d in df.loc[no_price, "ex_date"]]
            if known is not None and _same(known, df):
                report.unchanged.append(t)
                continue
            payload = {"events": events, "rights_prices": prices}
            raw = gzip.compress(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8"))
            storage.write_bytes(paths.corporate_actions_raw(t, fetch_day), raw)
            storage.write_parquet(paths.corporate_actions(t), df)
            report.updated[t] = len(df)
    finally:
        if own_client:
            client.close()
    return report


def _same(a: pd.DataFrame, b: pd.DataFrame) -> bool:
    def h(df: pd.DataFrame) -> str:
        return hashlib.sha256(pd.util.hash_pandas_object(df[COLUMNS], index=False).values.tobytes()).hexdigest()

    return len(a) == len(b) and h(a.reset_index(drop=True)) == h(b.reset_index(drop=True))


def pending(tickers: Iterable[str], storage: Storage | None = None) -> list[str]:
    """Các mã chưa có processed/corporate_actions — để chạy tiếp một lượt bị dừng (Ctrl+C, tắt máy).

    Mỗi mã được ghi ngay khi tải xong, nên mã đã có file là đã xong.
    """
    storage = storage or get_storage()
    tickers = list(dict.fromkeys(tickers))
    with ThreadPoolExecutor(8) as pool:
        have = list(pool.map(lambda t: storage.exists(paths.corporate_actions(t)), tickers))
    return [t for t, h in zip(tickers, have, strict=True) if not h]


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging
    from pipelines import unadjusted
    from pipelines.prices import resolve_tickers
    from sources.vci import VciClient

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--group", nargs="*", help="Nhóm mã: VN30, VN100, HOSE, HNX, UPCOM, DELISTED")
    ap.add_argument("--ticker", nargs="*", help="Danh sách mã")
    ap.add_argument("--rebuild-only", action="store_true", help="Không tải sự kiện, chỉ dựng lại giá gốc")
    ap.add_argument(
        "--resume", action="store_true", help="Chỉ tải mã chưa có dữ liệu sự kiện (chạy tiếp lượt bị dừng giữa chừng)"
    )
    args = ap.parse_args(argv)

    setup_logging(to_file=False)
    with VciClient() as vci:
        tickers = resolve_tickers(args.group, args.ticker, vci)
        exchanges = unadjusted.exchange_map(vci)
    if not args.rebuild_only:
        fetch_list = pending(tickers) if args.resume else tickers
        if args.resume:
            log.info("Chạy tiếp: bỏ qua %d mã đã có dữ liệu", len(tickers) - len(fetch_list))
        # Đo trên VN30: ~6,5 giây/mã (2–4 request, cách nhau MIN_INTERVAL)
        log.info("Tải sự kiện quyền %d mã (~%d phút)", len(fetch_list), max(1, round(len(fetch_list) * 6.5 / 60)))
        with VciIqClient(min_interval=MIN_INTERVAL) as client:
            rep = update(fetch_list, client=client)
        log.info("Sự kiện quyền: %s", rep.summary())
        if rep.no_rights_price:
            log.info("Thiếu giá quyền mua: %s", rep.no_rights_price)
    rb = unadjusted.update(tickers, exchanges=exchanges)
    log.info("Giá gốc: %s", rb.summary())


if __name__ == "__main__":
    main()
