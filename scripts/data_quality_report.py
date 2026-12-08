"""Báo cáo chất lượng dữ liệu giá (PROJECT_PLAN GĐ1).

    python -m scripts.data_quality_report                  # mọi mã có giá
    python -m scripts.data_quality_report --ticker FPT VCB
    python -m scripts.data_quality_report --show 30        # in 30 mã tệ nhất

Chỉ đọc kho dữ liệu, không gọi nguồn bên ngoài. Mỗi mã kiểm tra:
- Phiên thiếu so với lịch giao dịch (`core.calendar`). Đoạn thiếu > HALT_SESSIONS phiên liền
  nhau là ngừng giao dịch. Đoạn ngắn hơn chia ba loại — chỉ loại cuối là vấn đề:
    * quanh ngày chuyển sàn / huỷ niêm yết (cổ phiếu tạm ngừng vài phiên — ACB 12/2020);
    * mã ít thanh khoản lúc đó (< ILLIQUID đồng/phiên): Vietcap không trả nến cho phiên
      không có giao dịch;
    * mã bị hạn chế giao dịch — chỉ khớp lệnh thứ Sáu (FID, HBS 2025);
    * còn lại: **thiếu đáng ngờ** (nghi lỗi nguồn).
- Phiên rơi vào ngày nghỉ / cuối tuần, trùng ngày.
- Giá ≤ 0 hoặc thiếu, high/low không bao open/close, khối lượng âm.
- Tỉ lệ phiên không có giao dịch (khối lượng 0).
- Mã ngừng cập nhật (phiên cuối cũ hơn STALE_SESSIONS phiên) — có thể đã huỷ niêm yết.
- Nếu đã dựng giá gốc (`pipelines.unadjusted`): tỉ lệ phiên kiểm chứng được và số phiên
  vượt biên độ trần/sàn. Chưa có giá gốc: đếm phiên có giao dịch biến động > 50%.

Kết quả ghi vào reports/data_quality/{ngày}.parquet (mỗi mã một dòng) và .md (tóm tắt).
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pandas as pd

from core import calendar, paths
from core.storage import Storage, get_storage
from pipelines import corporate_actions as CA
from pipelines import unadjusted as U
from pipelines.prices import last_final_day

log = logging.getLogger(__name__)

HALT_SESSIONS = 5  # thiếu liền nhau nhiều hơn → coi là ngừng giao dịch, không phải lỗi nguồn
STALE_SESSIONS = 10
JUMP = 0.5  # biến động > 50% giữa hai phiên có giao dịch (khi chưa có giá gốc)
IO_WORKERS = 16
MAX_LISTED = 5  # số ngày ví dụ ghi trong mỗi ô
ILLIQUID = 1e9  # giá trị giao dịch trung vị (đồng/phiên, theo giá điều chỉnh) trước đoạn thiếu
LIQUIDITY_SESSIONS = 20
TRANSFER_WINDOW = pd.Timedelta(days=20)  # quanh ngày chuyển sàn / huỷ niêm yết
RESTRICTED_WINDOW = pd.Timedelta(days=60)  # xét các phiên có giao dịch quanh đoạn thiếu
RESTRICTED_FRIDAY_SHARE = 0.8  # ≥ 80% phiên rơi vào thứ Sáu → diện hạn chế giao dịch
RESTRICTED_MIN_SESSIONS = 4


def _fmt(days: Iterable[date]) -> str:
    days = list(days)
    out = ", ".join(d.isoformat() for d in days[:MAX_LISTED])
    return out + (f" … (+{len(days) - MAX_LISTED})" if len(days) > MAX_LISTED else "")


def missing_runs(have: Iterable[date], expected: list[date]) -> list[list[date]]:
    """Các đoạn ngày giao dịch liền nhau không có dữ liệu."""
    have = set(have)
    runs: list[list[date]] = []
    cur: list[date] = []
    for d in expected:
        if d in have:
            if cur:
                runs.append(cur)
                cur = []
        else:
            cur.append(d)
    if cur:
        runs.append(cur)
    return runs


def friday_only(dates: pd.Series, start: pd.Timestamp, end: pd.Timestamp) -> bool:
    """Quanh đoạn thiếu, mã gần như chỉ có phiên thứ Sáu (diện hạn chế giao dịch)."""
    near = dates[(dates >= start - RESTRICTED_WINDOW) & (dates <= end + RESTRICTED_WINDOW)]
    return len(near) >= RESTRICTED_MIN_SESSIONS and (near.dt.weekday == 4).mean() >= RESTRICTED_FRIDAY_SHARE


def classify_gaps(
    runs: list[list[date]], df: pd.DataFrame, actions: pd.DataFrame | None
) -> tuple[list[date], list[date], list[date], list[date]]:
    """Chia các phiên thiếu thành (đáng ngờ, không giao dịch, chuyển sàn, hạn chế giao dịch)."""
    transfers: list[pd.Timestamp] = []
    if actions is not None and not actions.empty:
        m = actions["kind"].isin([CA.MOVE, CA.DELISTING]) & actions["ex_date"].notna()
        transfers = list(pd.to_datetime(actions.loc[m, "ex_date"]))
    dates = pd.to_datetime(df["date"])
    traded = df.assign(date=dates, value=df["close"] * df["volume"])
    traded = traded[traded["volume"] > 0]
    suspicious: list[date] = []
    no_trade: list[date] = []
    transfer: list[date] = []
    restricted: list[date] = []
    for r in runs:
        start, end = pd.Timestamp(r[0]), pd.Timestamp(r[-1])
        if any(start - TRANSFER_WINDOW <= t <= end + TRANSFER_WINDOW for t in transfers):
            transfer += r
            continue
        if friday_only(dates, start, end):
            restricted += r
            continue
        before = traded.loc[traded["date"] < start, "value"].tail(LIQUIDITY_SESSIONS)
        if before.empty or before.median() < ILLIQUID:
            no_trade += r
        else:
            suspicious += r
    return suspicious, no_trade, transfer, restricted


def check_prices(
    ticker: str,
    df: pd.DataFrame,
    unadj: pd.DataFrame | None,
    last_day: date,
    actions: pd.DataFrame | None = None,
    listed: bool = True,
) -> dict:
    """Một dòng báo cáo cho một mã. `listed=False`: mã đã huỷ niêm yết — ngừng cập nhật là đúng."""
    row: dict = {"ticker": ticker, "sessions": len(df), "delisted": not listed}
    if df.empty:
        return row | {"problems": "không có dữ liệu"}
    dates = pd.to_datetime(df["date"]).dt.date
    first, last = dates.min(), dates.max()
    expected = calendar.trading_days(first, min(last, last_day))
    runs = missing_runs(dates, expected)
    short = [r for r in runs if len(r) <= HALT_SESSIONS]
    halts = [r for r in runs if len(r) > HALT_SESSIONS]
    suspicious, no_trade, transfer, restricted = classify_gaps(short, df, actions)
    off_days = sorted(d for d in set(dates) if not calendar.is_trading_day(d))
    px = df[["open", "high", "low", "close"]]
    bad_px = int(((px <= 0) | px.isna()).any(axis=1).sum())
    bad_hl = int(
        (
            (df["high"] < df[["open", "close", "low"]].max(axis=1) - 1e-6)
            | (df["low"] > df[["open", "close", "high"]].min(axis=1) + 1e-6)
        ).sum()
    )
    stale = len(calendar.trading_days(last, last_day)) - 1 if listed and last < last_day else 0
    row |= {
        "first": first,
        "last": last,
        "missing": len(suspicious),
        "missing_days": _fmt(suspicious),
        "no_trade_gaps": len(no_trade),
        "transfer_gaps": len(transfer),
        "restricted_gaps": len(restricted),
        "halts": len(halts),
        "halt_sessions": sum(len(r) for r in halts),
        "longest_halt": f"{halts_max[0].isoformat()} → {halts_max[-1].isoformat()}"
        if (halts_max := max(halts, key=len, default=None))
        else "",
        "off_days": len(off_days),
        "off_days_list": _fmt(off_days),
        "duplicates": int(dates.duplicated().sum()),
        "bad_price": bad_px,
        "bad_high_low": bad_hl,
        "negative_volume": int((df["volume"] < 0).sum()),
        "zero_volume_share": float((df["volume"].fillna(0) == 0).mean()),
        "stale_sessions": stale,
    }
    if unadj is not None and not unadj.empty:
        row["verified_share"] = float(unadj["verified"].mean())
        row["outside_band"] = len(U.outside_band(unadj))
        row["at_ceiling"] = int(unadj["at_ceiling"].fillna(False).sum())
        row["at_floor"] = int(unadj["at_floor"].fillna(False).sum())
    else:
        traded = df.loc[df["volume"] > 0, "close"]
        row["jumps_over_50pct"] = int((traded.pct_change().abs() > JUMP).sum())
    row["problems"] = "; ".join(problems(row))
    return row


def problems(row: dict) -> list[str]:
    out = []
    if row.get("missing"):
        out.append(f"thiếu {row['missing']} phiên đáng ngờ")
    if row.get("off_days"):
        out.append(f"{row['off_days']} phiên vào ngày nghỉ")
    if row.get("duplicates"):
        out.append(f"{row['duplicates']} phiên trùng")
    if row.get("bad_price"):
        out.append(f"{row['bad_price']} phiên giá lỗi")
    if row.get("bad_high_low"):
        out.append(f"{row['bad_high_low']} phiên high/low lỗi")
    if row.get("negative_volume"):
        out.append("khối lượng âm")
    if row.get("stale_sessions", 0) > STALE_SESSIONS:
        out.append(f"ngừng cập nhật {row['stale_sessions']} phiên")
    if "verified_share" in row and row["verified_share"] < 0.99:
        out.append(f"giá gốc kiểm chứng {row['verified_share']:.0%}")
    if row.get("outside_band"):
        out.append(f"{row['outside_band']} phiên vượt biên độ")
    if row.get("jumps_over_50pct"):
        out.append(f"{row['jumps_over_50pct']} phiên biến động > 50%")
    return out


def build(
    tickers: Iterable[str],
    storage: Storage | None = None,
    last_day: date | None = None,
    delisted: set[str] | None = None,
) -> pd.DataFrame:
    storage = storage or get_storage()
    last_day = last_day or last_final_day()
    delisted = delisted or set()

    def one(t: str) -> dict:
        key = paths.price_processed(t)
        if not storage.exists(key):
            return {"ticker": t, "sessions": 0, "problems": "không có dữ liệu giá"}
        uk = paths.price_unadjusted(t)
        unadj = storage.read_parquet(uk) if storage.exists(uk) else None
        return check_prices(t, storage.read_parquet(key), unadj, last_day, CA.load(t, storage), t not in delisted)

    with ThreadPoolExecutor(IO_WORKERS) as pool:
        rows = list(pool.map(one, list(dict.fromkeys(tickers))))
    out = pd.DataFrame(rows)
    out["n_problems"] = out["problems"].fillna("").str.count(";") + (out["problems"].fillna("") != "")
    return out.sort_values(["n_problems", "ticker"], ascending=[False, True]).reset_index(drop=True)


def summary_md(rep: pd.DataFrame, run_day: date) -> str:
    n = len(rep)
    ok = int((rep["n_problems"] == 0).sum())

    def total(col: str) -> int:
        return int(rep[col].fillna(0).sum()) if col in rep else 0

    def count(col: str, cond=lambda s: s > 0) -> int:
        return int(cond(rep[col].fillna(0)).sum()) if col in rep else 0

    lines = [
        f"# Chất lượng dữ liệu giá — {run_day.isoformat()}",
        "",
        f"- Số mã: **{n}**, không có vấn đề: **{ok}** ({ok / n:.0%})" if n else "- Không có mã nào",
        f"- Thiếu phiên đáng ngờ: {total('missing')} phiên ở {count('missing')} mã "
        f"(không tính {total('no_trade_gaps')} phiên mã ít thanh khoản không có giao dịch, "
        f"{total('transfer_gaps')} phiên quanh chuyển sàn, "
        f"{total('restricted_gaps')} phiên của mã chỉ giao dịch thứ Sáu)",
        f"- Ngừng giao dịch dài (> {HALT_SESSIONS} phiên): {total('halts')} lần ở {count('halts')} mã",
        f"- Phiên vào ngày nghỉ: {total('off_days')}; trùng ngày: {total('duplicates')}",
        f"- Giá lỗi: {total('bad_price')}; high/low lỗi: {total('bad_high_low')}",
        f"- Ngừng cập nhật > {STALE_SESSIONS} phiên: {count('stale_sessions', lambda s: s > STALE_SESSIONS)} mã"
        f" (không tính {count('delisted')} mã đã huỷ niêm yết)",
    ]
    if "verified_share" in rep:
        v = rep["verified_share"].dropna()
        lines += [
            f"- Có giá gốc: {len(v)} mã; kiểm chứng trung bình {v.mean():.1%}, {int((v >= 0.99).sum())} mã ≥ 99%",
            f"- Vượt biên độ trần/sàn: {total('outside_band')} phiên ở {count('outside_band')} mã",
        ]
    if "jumps_over_50pct" in rep:
        lines.append(f"- Chưa có giá gốc, biến động > 50%: {total('jumps_over_50pct')} phiên")
    worst = rep[rep["n_problems"] > 0].head(30)
    if len(worst):
        lines += ["", "## Mã nhiều vấn đề nhất", "", "| Mã | Vấn đề | Ví dụ ngày thiếu |", "|---|---|---|"]
        for r in worst.itertuples():
            lines.append(f"| {r.ticker} | {r.problems} | {getattr(r, 'missing_days', '') or ''} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ticker", nargs="*", help="Danh sách mã (mặc định: mọi mã có giá)")
    ap.add_argument("--show", type=int, default=20, help="Số mã tệ nhất in ra màn hình")
    ap.add_argument("--no-save", action="store_true", help="Chỉ in, không ghi báo cáo")
    args = ap.parse_args(argv)

    setup_logging(to_file=False)
    storage = get_storage()
    prefix = "processed/prices/"
    tickers = args.ticker or sorted(
        k[len(prefix) : -len(".parquet")] for k in storage.list(prefix) if k.endswith(".parquet")
    )
    delisted: set[str] = set()
    if storage.exists(paths.SYMBOLS):
        ref = storage.read_parquet(paths.SYMBOLS)
        delisted = set(ref.loc[~ref["listed"], "symbol"])
    else:
        log.warning("Chưa có danh mục mã (python -m pipelines.symbols) — mã đã huỷ sẽ bị tính là ngừng cập nhật")
    log.info("Kiểm tra %d mã (%d đã huỷ niêm yết)", len(tickers), len(delisted & set(tickers)))
    rep = build(tickers, storage, delisted=delisted)
    run_day = calendar.now().date()
    md = summary_md(rep, run_day)
    log.info("\n%s", md.split("\n## ")[0])
    if args.show:
        cols = [c for c in ("ticker", "problems", "missing_days", "longest_halt") if c in rep]
        with pd.option_context("display.width", 250, "display.max_colwidth", 120):
            log.info("\n%s", rep.loc[rep["n_problems"] > 0, cols].head(args.show).to_string(index=False))
    if not args.no_save:
        out = rep.copy()
        for col in ("first", "last"):
            if col in out:
                out[col] = pd.to_datetime(out[col])
        storage.write_parquet(paths.data_quality_report(run_day), out)
        storage.write_bytes(paths.data_quality_report(run_day, "md"), md.encode("utf-8"))
        log.info("Đã ghi %s", paths.data_quality_report(run_day, "md"))


if __name__ == "__main__":
    main()
