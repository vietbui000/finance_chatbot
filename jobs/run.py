"""Chạy tay task cuối ngày — cùng cách ghi `job_runs` và nhắn admin như khi chạy theo lịch.

python -m jobs.run list                  # các task, lịch, trạng thái lần gần nhất
python -m jobs.run update_prices         # chạy một task (run_date = hôm nay)
python -m jobs.run update_prices --date 2026-12-05
python -m jobs.run due                   # chạy mọi task đang đến hạn (như một vòng của lịch), rồi thoát
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import date, timedelta

from core import calendar
from jobs import notify as N
from jobs import runs as R
from jobs import scheduler as S
from jobs.tasks import BY_NAME, TASKS

log = logging.getLogger(__name__)


def table() -> str:
    now = calendar.now()
    history = R.recent(now.date() - timedelta(days=S.LOOKBACK_DAYS + 1))
    lines = [f"{'task':<26}{'lịch':<14}{'lần gần nhất':<14}{'trạng thái':<12}lần tới"]
    for t in TASKS:
        occ = S.last_occurrence(t, now)
        st = S.state(t.name, occ[0], history) if occ else None
        status = (
            "—"
            if st is None
            else ("done" if st.done else "running" if st.running else f"failed×{st.failures}" if st.failures else "chờ")
        )
        nxt = S.next_occurrence(t, now)
        when = f"{nxt:%d/%m %H:%M}" if nxt else "—"
        lines.append(
            f"{t.name:<26}{t.days + ' ' + t.at.strftime('%H:%M'):<14}"
            f"{occ[0].isoformat() if occ else '—':<14}{status:<12}{when}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("task", help="Tên task, 'list' hoặc 'due'")
    ap.add_argument("--date", type=date.fromisoformat, help="run_date (mặc định hôm nay)")
    args = ap.parse_args(argv)
    setup_logging()

    if args.task == "list":
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # console Windows mặc định cp1252
        sys.stdout.write(table() + "\n")
        return
    notify = N.admin_notifier()
    if args.task == "due":
        ran = asyncio.run(S.tick(notify=notify))
        log.info("Đã chạy: %s", ", ".join(ran) or "không có task nào đến hạn")
        return
    task = BY_NAME.get(args.task)
    if task is None:
        raise SystemExit(f"Không có task {args.task!r}. Có: {', '.join(BY_NAME)}")
    res = asyncio.run(S.run_task(task, args.date or calendar.now().date(), notify))
    if not res.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
