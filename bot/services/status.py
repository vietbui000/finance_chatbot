"""Trạng thái task cuối ngày cho lệnh admin /trangthai — đọc job_runs, không import telegram."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from core import calendar
from jobs import runs as R
from jobs import scheduler as S
from jobs.tasks import TASKS, Task

DONE, RUNNING, FAILED, GAVE_UP, WAITING, BLOCKED = "done", "running", "failed", "gave_up", "waiting", "blocked"
ICON = {DONE: "✅", RUNNING: "⏳", FAILED: "🔁", GAVE_UP: "❌", WAITING: "🕒", BLOCKED: "⏸"}


@dataclass(frozen=True)
class TaskStatus:
    task: Task
    run_date: date | None
    status: str | None  # None: chưa tới lần chạy đầu tiên
    last: R.Run | None
    failures: int
    next_at: datetime | None

    @property
    def icon(self) -> str:
        return ICON.get(self.status or "", "·")


def collect(now: datetime | None = None, history: list[R.Run] | None = None) -> list[TaskStatus]:
    now = calendar.to_vn(now) if now else calendar.now()
    if history is None:
        history = R.recent(now.date() - timedelta(days=S.LOOKBACK_DAYS + 1))
    out = []
    for t in TASKS:
        occ = S.last_occurrence(t, now)
        nxt = S.next_occurrence(t, now)
        if occ is None:
            out.append(TaskStatus(t, None, None, None, 0, nxt))
            continue
        d = occ[0]
        st = S.state(t.name, d, history)
        if st.done:
            status = DONE
        elif st.running:
            status = RUNNING
        elif st.failures >= S.MAX_ATTEMPTS:
            status = GAVE_UP
        elif st.failures:
            status = FAILED
        elif not all(S.state(dep, d, history).done for dep in t.after):
            status = BLOCKED
        else:
            status = WAITING
        out.append(TaskStatus(t, d, status, st.last, st.failures, nxt))
    return out


def problems(rows: list[TaskStatus]) -> list[TaskStatus]:
    return [r for r in rows if r.status in (FAILED, GAVE_UP)]
