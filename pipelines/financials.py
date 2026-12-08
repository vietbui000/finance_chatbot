"""Pipeline báo cáo tài chính (ARCHITECTURE §4.1, PROJECT_PLAN GĐ1).

    python -m pipelines.financials --group VN30         # VN30
    python -m pipelines.financials --ticker FPT VCB     # vài mã
    python -m pipelines.financials --group HOSE HNX UPCOM  # toàn thị trường (~1–2 giờ)
    python -m pipelines.financials --group VN30 --force # ghi lại dù nguồn không đổi

Nguồn: Vietcap IQ (sources/vci_iq.py), từ 2018, theo năm và theo quý. Mỗi mã:
1. Tải 4 báo cáo + danh mục chỉ tiêu + chỉ số tài chính.
2. So mã băm với lần trước: không đổi → bỏ qua (BCTC chỉ đổi vài lần mỗi quý).
3. Lưu nguyên bản: raw/financials/{MÃ}/{ngày tải}.json.gz — giữ lại các lần nguồn sửa số liệu.
4. Ghi processed/financials/{report}/{period}/{MÃ}.parquet, mỗi dòng một kỳ:
     year, [quarter], period_end, published_date, published_estimated,
     source_created_at, source_updated_at, <mã chỉ tiêu: isa3, bsa53...>
   report: balance_sheet, income_statement, cash_flow, note, ratio · period: year, quarter
   Tên chỉ tiêu ở processed/financials/items/{MÃ}.parquet.

**Ngày công bố:** số liệu một kỳ chỉ được dùng **từ phiên sau `published_date`**
(dùng `known_at()`), để backtest không "nhìn trước". Nguồn không có ngày công bố
→ ước tính theo hạn luật định (quý +45 ngày, năm +90 ngày), `published_estimated=True`.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import logging
import re
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import pandas as pd

from core import calendar, paths
from core.storage import Storage, get_storage
from sources.vci_iq import VciIqClient, VciIqError

log = logging.getLogger(__name__)

REPORTS = {
    "BALANCE_SHEET": "balance_sheet",
    "INCOME_STATEMENT": "income_statement",
    "CASH_FLOW": "cash_flow",
    "NOTE": "note",
}
RATIO = "ratio"
PERIODS = ("year", "quarter")
ANNUAL = 5  # lengthReport / quarter = 5 nghĩa là cả năm
DEADLINE = {"quarter": 45, "year": 90}  # ngày sau kỳ — hạn công bố muộn nhất (TT 96/2020)
BALANCE_TOLERANCE = 0.005  # Tổng tài sản lệch Tổng nguồn vốn > 0,5% → báo lỗi
IO_WORKERS = 4

_ITEM_RE = re.compile(r"^[a-z]{3}\d+$")
_META_COLS = ["published_date", "published_estimated", "source_created_at", "source_updated_at"]
_RATIO_DROP = {"year", "quarter", "yearReport", "lengthReport", "ratioTTMId", "ratioType", "organCode", "ticker"}

# Chỉ tiêu chính dùng chung cho mọi loại doanh nghiệp (cùng mã ở mọi bộ chỉ tiêu)
TOTAL_ASSETS, TOTAL_RESOURCES, LIABILITIES, EQUITY = "bsa53", "bsa96", "bsa54", "bsa78"
PRE_TAX, NET_PROFIT, PARENT_PROFIT, EPS = "isa16", "isa20", "isa22", "isa23"
# Chỉ tiêu "doanh thu" khác nhau theo loại doanh nghiệp
REVENUE = {"general": "isa3", "securities": "isa3", "bank": "isb38", "insurance": "isi105"}


@dataclass
class UpdateReport:
    updated: dict[str, str] = field(default_factory=dict)  # mã → kỳ mới nhất
    unchanged: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # nguồn không có BCTC (quỹ, mã sai...)
    failed: dict[str, str] = field(default_factory=dict)
    problems: dict[str, list[str]] = field(default_factory=dict)

    def summary(self) -> str:
        return (
            f"cập nhật {len(self.updated)}, không đổi {len(self.unchanged)}, "
            f"không có BCTC {len(self.missing)}, lỗi tải {len(self.failed)}, lỗi dữ liệu {len(self.problems)}"
        )

    def merge(self, other: UpdateReport) -> None:
        self.updated |= other.updated
        self.unchanged += other.unchanged
        self.missing += other.missing
        self.failed |= other.failed
        self.problems |= other.problems


# ---------- chuẩn hoá ----------
def company_type(metrics: dict[str, list[dict]]) -> str:
    """general / bank / securities / insurance — theo bộ chỉ tiêu nguồn gán cho mã."""
    fields = {m.get("field") for m in metrics.get("INCOME_STATEMENT", [])}
    if "isb27" in fields:  # thu nhập lãi thuần
        return "bank"
    if any(f and f.startswith("iss") for f in fields):
        return "securities"
    if any(f and f.startswith("isi") for f in fields):
        return "insurance"
    return "general"


def items_table(metrics: dict[str, list[dict]]) -> pd.DataFrame:
    """Danh mục chỉ tiêu; bỏ dòng tiêu đề (không có mã) và mã lặp (nguồn đôi khi gán trùng)."""
    rows = []
    for section, report in REPORTS.items():
        seen = set()
        for i, m in enumerate(metrics.get(section) or []):
            fid = (m.get("field") or "").lower()
            if not fid or fid in seen:
                continue
            seen.add(fid)
            rows.append(
                {
                    "report": report,
                    "item_id": fid,
                    "item": m.get("titleVi") or m.get("fullTitleVi") or fid,
                    "item_en": m.get("titleEn") or m.get("fullTitleEn") or fid,
                    "level": int(m.get("level") or 1),
                    "parent": (m.get("parent") or "").lower() or None,
                    "order": i,
                }
            )
    cols = ["report", "item_id", "item", "item_en", "level", "parent", "order"]
    return pd.DataFrame(rows, columns=cols)


def period_end(year: int, quarter: int | None) -> date:
    if quarter is None:
        return date(year, 12, 31)
    return (pd.Timestamp(year=year, month=3 * quarter, day=1) + pd.offsets.MonthEnd(0)).date()


def _day(s: object) -> pd.Timestamp | None:
    if not s:
        return None
    ts = pd.to_datetime(s, errors="coerce")
    return None if pd.isna(ts) else ts


def _published(raw: object, period: str, end: date) -> tuple[pd.Timestamp, bool]:
    ts = _day(raw)
    if ts is not None and ts.date() > end:
        return ts.normalize(), False
    return pd.Timestamp(end + timedelta(days=DEADLINE[period])), True


def parse_statement(rows: list[dict], period: str, fields: list[str]) -> pd.DataFrame:
    """Một báo cáo, một loại kỳ → bảng mỗi dòng một kỳ, cột là mã chỉ tiêu.

    Giữ các chỉ tiêu thuộc bộ chỉ tiêu của mã (`fields`), cộng chỉ tiêu ngoài bộ mà có số khác 0.
    """
    out = []
    for r in rows:
        year = int(r["yearReport"])
        length = int(r.get("lengthReport") or ANNUAL)
        if (period == "year") != (length == ANNUAL):
            continue
        quarter = None if period == "year" else length
        end = period_end(year, quarter)
        pub, est = _published(r.get("publicDate"), period, end)
        rec: dict[str, object] = {"year": year}
        if quarter is not None:
            rec["quarter"] = quarter
        rec |= {
            "period_end": pd.Timestamp(end),
            "published_date": pub,
            "published_estimated": est,
            "source_created_at": _day(r.get("createDate")),
            "source_updated_at": _day(r.get("updateDate")),
        }
        for k, v in r.items():
            if _ITEM_RE.match(k):
                rec[k] = float(v) if isinstance(v, int | float) else None
        out.append(rec)

    keys = ["year"] if period == "year" else ["year", "quarter"]
    base = [*keys, "period_end", *_META_COLS]
    if not out:
        return pd.DataFrame(columns=base + fields)
    df = pd.DataFrame(out)
    df = df.sort_values([*keys, "source_updated_at"]).drop_duplicates(keys, keep="last")
    wanted = set(fields)
    extra = [
        c for c in df.columns if _ITEM_RE.match(c) and c not in wanted and (pd.to_numeric(df[c]).fillna(0) != 0).any()
    ]
    if extra:
        log.debug("Chỉ tiêu ngoài bộ chỉ tiêu nhưng có số: %s", ", ".join(extra))
    items = [c for c in fields if c in df.columns] + sorted(extra, key=_item_order)
    df = df[base + items].reset_index(drop=True)
    for c in ("source_created_at", "source_updated_at"):
        df[c] = pd.to_datetime(df[c])
    df[items] = df[items].astype("float64")
    return df


def _item_order(c: str) -> tuple[str, int]:
    m = re.match(r"([a-z]+)(\d+)", c)
    return (m.group(1), int(m.group(2))) if m else (c, 0)


def parse_ratios(rows: list[dict], period: str, dates: pd.DataFrame) -> pd.DataFrame:
    """Chỉ số tài chính (4 quý gần nhất); ngày công bố lấy theo BCTC cùng kỳ (`dates`)."""
    keys = ["year"] if period == "year" else ["year", "quarter"]
    out = []
    for r in rows:
        q = int(r.get("quarter") or ANNUAL)
        if (period == "year") != (q == ANNUAL):
            continue
        rec: dict[str, object] = {"year": int(r.get("year") or r.get("yearReport"))}
        if period == "quarter":
            rec["quarter"] = q
        for k, v in r.items():
            if k not in _RATIO_DROP and (v is None or isinstance(v, int | float)) and not isinstance(v, bool):
                rec[k] = float(v) if v is not None else None
        out.append(rec)
    if not out:
        return pd.DataFrame(columns=[*keys, "period_end", *_META_COLS])
    df = pd.DataFrame(out).drop_duplicates(keys, keep="last")
    df = df.dropna(axis=1, how="all")
    values = [c for c in df.columns if c not in keys]
    quarters = df["quarter"] if period == "quarter" else [None] * len(df)
    df["period_end"] = [
        pd.Timestamp(period_end(int(y), None if q is None else int(q)))
        for y, q in zip(df["year"], quarters, strict=True)
    ]
    meta = dates[[*keys, *_META_COLS]] if len(dates) else pd.DataFrame(columns=[*keys, *_META_COLS])
    df = df.merge(meta, on=keys, how="left")
    no_date = df["published_date"].isna()
    if no_date.any():
        df.loc[no_date, "published_date"] = [
            pd.Timestamp(e.date() + timedelta(days=DEADLINE[period])) for e in df.loc[no_date, "period_end"]
        ]
        df.loc[no_date, "published_estimated"] = True
    df["published_date"] = pd.to_datetime(df["published_date"])
    df["published_estimated"] = df["published_estimated"].astype(bool)
    for c in ("source_created_at", "source_updated_at"):
        df[c] = pd.to_datetime(df[c])
    df[values] = df[values].astype("float64")
    return df[[*keys, "period_end", *_META_COLS, *values]].sort_values(keys).reset_index(drop=True)


def build(payload: dict) -> tuple[dict[tuple[str, str], pd.DataFrame], pd.DataFrame, str]:
    """Phản hồi nguồn của một mã → ({(report, period): bảng}, danh mục chỉ tiêu, loại doanh nghiệp)."""
    metrics = payload.get("metrics") or {}
    items = items_table(metrics)
    frames: dict[tuple[str, str], pd.DataFrame] = {}
    for section, report in REPORTS.items():
        fields = items.loc[items["report"] == report, "item_id"].tolist()
        data = payload["statements"].get(section) or {}
        for period in PERIODS:
            rows = data.get("years" if period == "year" else "quarters") or []
            frames[(report, period)] = parse_statement(rows, period, fields)
    for period in PERIODS:
        frames[(RATIO, period)] = parse_ratios(
            payload.get("ratios") or [], period, frames[("income_statement", period)]
        )
    return frames, items, company_type(metrics)


def validate(frames: dict[tuple[str, str], pd.DataFrame]) -> list[str]:
    issues = []
    for period in PERIODS:
        bs = frames.get(("balance_sheet", period))
        if bs is not None and len(bs) and {TOTAL_ASSETS, TOTAL_RESOURCES} <= set(bs.columns):
            a, r = bs[TOTAL_ASSETS], bs[TOTAL_RESOURCES]
            bad = (a - r).abs() > BALANCE_TOLERANCE * a.abs().clip(lower=1)
            if bad.any():
                issues.append(f"{int(bad.sum())} kỳ ({period}) tổng tài sản ≠ tổng nguồn vốn")
        inc = frames.get(("income_statement", period))
        if inc is not None and len(inc):
            est = int(inc["published_estimated"].sum())
            if est:
                issues.append(f"{est} kỳ ({period}) không có ngày công bố — đã ước tính theo hạn luật định")
    # Không có BCTC quý không phải lỗi: nhiều công ty UPCOM chỉ phải công bố BCTC năm.
    return issues


def known_at(df: pd.DataFrame, as_of: date | datetime) -> pd.DataFrame:
    """Các kỳ đã công bố **trước** ngày `as_of` — dùng cho backtest/model (không nhìn trước)."""
    return df[df["published_date"] < pd.Timestamp(as_of).normalize()]


def latest_label(frames: dict[tuple[str, str], pd.DataFrame]) -> str:
    q = frames.get(("income_statement", "quarter"))
    if q is not None and not q.empty:
        last = q.iloc[-1]
        return f"Q{int(last['quarter'])}/{int(last['year'])}"
    y = frames.get(("income_statement", "year"))
    if y is not None and not y.empty:
        return f"Năm {int(y.iloc[-1]['year'])}"
    return "—"


# ---------- lưu trữ ----------
def digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def load(report: str, period: str, ticker: str, storage: Storage | None = None) -> pd.DataFrame | None:
    storage = storage or get_storage()
    key = paths.financials_processed(report, period, ticker)
    return storage.read_parquet(key) if storage.exists(key) else None


def _save(storage: Storage, ticker: str, payload: dict, sha: str, fetch_day: date) -> tuple[str, list[str]]:
    raw = gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    storage.write_bytes(paths.financials_raw(ticker, fetch_day), raw)
    frames, items, ctype = build(payload)
    for (report, period), df in frames.items():
        storage.write_parquet(paths.financials_processed(report, period, ticker), df)
    storage.write_parquet(paths.financials_items(ticker), items)
    storage.write_json(
        paths.financials_state(ticker),
        {"sha256": sha, "fetched": fetch_day.isoformat(), "company_type": ctype, "latest": latest_label(frames)},
    )
    return latest_label(frames), validate(frames)


def update(
    tickers: Iterable[str],
    *,
    force: bool = False,
    client: VciIqClient | None = None,
    storage: Storage | None = None,
    now: datetime | None = None,
) -> UpdateReport:
    storage = storage or get_storage()
    own_client = client is None
    client = client or VciIqClient()
    fetch_day = (calendar.to_vn(now) if now else calendar.now()).date()
    report = UpdateReport()
    pending: dict[str, Future] = {}
    try:
        # Tải tuần tự (giới hạn tốc độ nguồn), ghi kho ở luồng khác để không phải chờ MinIO.
        with ThreadPoolExecutor(IO_WORKERS) as pool:
            for t in dict.fromkeys(tickers):
                try:
                    payload = client.financials(t)
                except VciIqError as e:
                    log.warning("%s: %s", t, e)
                    report.failed[t] = str(e)
                    continue
                if payload is None:
                    report.missing.append(t)
                    continue
                sha = digest(payload)
                state_key = paths.financials_state(t)
                if not force and storage.exists(state_key) and storage.read_json(state_key).get("sha256") == sha:
                    report.unchanged.append(t)
                    continue
                pending[t] = pool.submit(_save, storage, t, payload, sha, fetch_day)
            for t, fut in pending.items():
                try:
                    latest, issues = fut.result()
                except Exception as e:  # một mã ghi lỗi không làm dừng cả lô
                    log.exception("%s: lỗi khi xử lý/ghi BCTC", t)
                    report.failed[t] = f"xử lý/ghi: {e}"
                    continue
                report.updated[t] = latest
                if issues:
                    report.problems[t] = issues
                    log.info("%s: %s", t, "; ".join(issues))
    finally:
        if own_client:
            client.close()
    return report


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging
    from pipelines.prices import resolve_tickers
    from sources.vci import VciClient

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--group", nargs="*", help="Nhóm mã: VN30, VN100, HOSE, HNX, UPCOM, DELISTED")
    ap.add_argument("--ticker", nargs="*", help="Danh sách mã")
    ap.add_argument("--force", action="store_true", help="Ghi lại dù nguồn không đổi")
    args = ap.parse_args(argv)

    setup_logging(to_file=False)
    with VciClient() as vci:
        tickers = resolve_tickers(args.group, args.ticker, vci)
    log.info("Cập nhật BCTC %d mã", len(tickers))
    rep = UpdateReport()
    chunk = 50
    with VciIqClient() as client:
        for i in range(0, len(tickers), chunk):
            part = update(tickers[i : i + chunk], force=args.force, client=client)
            rep.merge(part)
            log.info("Lô %d/%d: %s", i // chunk + 1, -(-len(tickers) // chunk), part.summary())
    log.info("Xong: %s", rep.summary())
    if rep.missing:
        log.info("Không có BCTC: %s", ", ".join(rep.missing))
    if rep.failed:
        log.warning("Lỗi tải: %s", ", ".join(rep.failed))


if __name__ == "__main__":
    main()
