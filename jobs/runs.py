"""Nhật ký chạy task — bảng `job_runs` (core/schema.py): mỗi lần chạy một dòng.

Cột `error`: lỗi khi `failed`; khi `done` có thể chứa cảnh báo (dòng WARNING/ERROR trong log của task).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import Engine, select, update

from core import calendar
from core.db import connect
from core.schema import job_runs

RUNNING, DONE, FAILED = "running", "done", "failed"
INTERRUPTED = "Bị ngắt: tiến trình chính dừng khi task đang chạy"


@dataclass(frozen=True)
class Run:
    id: int
    task: str
    run_date: date
    started_at: datetime
    finished_at: datetime | None
    status: str
    error: str | None

    @property
    def seconds(self) -> float | None:
        return (self.finished_at - self.started_at).total_seconds() if self.finished_at else None


def _vn(dt: datetime | None) -> datetime | None:
    # SQLite trả datetime không múi giờ (đã lưu theo giờ VN) — gắn lại múi giờ
    return calendar.to_vn(dt) if dt is not None else None


def _run(r) -> Run:
    return Run(r.id, r.task, date.fromisoformat(r.run_date), _vn(r.started_at), _vn(r.finished_at), r.status, r.error)


def start(task: str, run_date: date, now: datetime | None = None, engine: Engine | None = None) -> int:
    with connect(engine) as c:
        res = c.execute(
            job_runs.insert().values(
                task=task, run_date=run_date.isoformat(), started_at=now or calendar.now(), status=RUNNING
            )
        )
        return int(res.inserted_primary_key[0])


def finish(
    run_id: int, status: str, error: str | None = None, now: datetime | None = None, engine: Engine | None = None
) -> None:
    if status not in (DONE, FAILED):
        raise ValueError(status)
    with connect(engine) as c:
        c.execute(
            update(job_runs)
            .where(job_runs.c.id == run_id)
            .values(status=status, error=error, finished_at=now or calendar.now())
        )


def mark_interrupted(now: datetime | None = None, engine: Engine | None = None) -> int:
    """Lúc khởi động: lần chạy còn `running` (tiến trình trước chết giữa chừng) → `failed`."""
    with connect(engine) as c:
        res = c.execute(
            update(job_runs)
            .where(job_runs.c.status == RUNNING)
            .values(status=FAILED, error=INTERRUPTED, finished_at=now or calendar.now())
        )
        return res.rowcount or 0


def recent(since: date, engine: Engine | None = None) -> list[Run]:
    """Mọi lần chạy có run_date ≥ since, cũ trước."""
    with connect(engine) as c:
        rows = c.execute(select(job_runs).where(job_runs.c.run_date >= since.isoformat()).order_by(job_runs.c.id)).all()
    return [_run(r) for r in rows]
