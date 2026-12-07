"""Pipeline chỉ số thị trường + sinh lịch ngày nghỉ (PROJECT_PLAN GĐ1).

    python -m pipelines.indices                 # cập nhật VNINDEX, VN30, HNXIndex
    python -m pipelines.indices --full          # tải lại toàn bộ
    python -m pipelines.indices --holidays      # cập nhật xong thì sinh lại config/holidays.yaml

Ngày nghỉ quá khứ = ngày thứ 2–6 không có phiên VN-Index. Ngày nghỉ sau phiên
cuối cùng trong dữ liệu (điền tay theo thông báo của HOSE) được giữ nguyên.
"""

from __future__ import annotations

import argparse
import logging
from datetime import date
from pathlib import Path

import pandas as pd
import yaml

from core import calendar, paths
from core.storage import Storage, get_storage
from pipelines import prices
from sources.vci import VciClient

log = logging.getLogger(__name__)

INDICES = ["VNINDEX", "VN30", "HNXIndex"]
CALENDAR_INDEX = "VNINDEX"

_HEADER = """\
# Ngày nghỉ giao dịch (không tính thứ 7, chủ nhật) — đọc bởi core/calendar.py
#
# - Quá khứ: sinh tự động từ lịch sử VN-Index bằng `python -m pipelines.indices --holidays`
#   (ngày thường mà không có phiên). Đừng sửa tay phần này — sẽ bị ghi đè.
# - Tương lai (sau phiên cuối trong dữ liệu): điền tay theo thông báo lịch nghỉ của HOSE;
#   phần này được giữ nguyên khi sinh lại.
#
# Định dạng:
# 2027:
#   - 2027-01-01
"""


def update(full: bool = False, client: VciClient | None = None, storage: Storage | None = None, **kw):
    return prices.update(
        INDICES,
        full=full,
        client=client,
        storage=storage,
        key_fn=paths.index_processed,
        raw_fn=paths.index_raw,
        value_mode="normalize",
        **kw,
    )


def derive_holidays(session_dates: pd.Series) -> list[date]:
    """Ngày thứ 2–6 nằm giữa phiên đầu và phiên cuối mà không có phiên nào."""
    d = pd.to_datetime(session_dates).dt.normalize()
    weekdays = pd.bdate_range(d.min(), d.max())
    return [x.date() for x in weekdays.difference(pd.DatetimeIndex(d.unique()))]


def write_holidays(past: list[date], last_session: date, path: Path = calendar.HOLIDAYS_FILE) -> int:
    """Ghi lại holidays.yaml: phần quá khứ từ dữ liệu + giữ ngày nghỉ tương lai đã điền tay."""
    future = sorted(d for d in calendar.load_holidays(path) if d > last_session)
    by_year: dict[int, list[date]] = {}
    for d in sorted(set(past) | set(future)):
        by_year.setdefault(d.year, []).append(d)
    body = yaml.safe_dump({y: ds for y, ds in sorted(by_year.items())}, sort_keys=False, allow_unicode=True)
    Path(path).write_text(_HEADER + "\n" + body, encoding="utf-8")
    calendar.load_holidays.cache_clear()
    return len(past)


def refresh_holidays(storage: Storage | None = None) -> int:
    storage = storage or get_storage()
    df = storage.read_parquet(paths.index_processed(CALENDAR_INDEX))
    past = derive_holidays(df["date"])
    n = write_holidays(past, df["date"].max().date())
    per_year = pd.Series([d.year for d in past]).value_counts().sort_index()
    log.info("Ngày nghỉ theo năm: %s", " · ".join(f"{y}: {c}" for y, c in per_year.items()))
    return n


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--holidays", action="store_true", help="Sinh lại config/holidays.yaml từ VN-Index")
    args = ap.parse_args(argv)

    setup_logging(to_file=False)
    rep = update(full=args.full)
    log.info("Chỉ số: %s", rep.summary())
    if args.holidays:
        n = refresh_holidays()
        log.info("Đã ghi %d ngày nghỉ vào %s", n, calendar.HOLIDAYS_FILE)


if __name__ == "__main__":
    main()
