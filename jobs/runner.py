"""Chạy một task trong tiến trình con: `python -m <module> <args>`, log riêng, giới hạn thời gian.

Log mỗi lần chạy: logs/jobs/{task}/{run_date}_{giờ bắt đầu}.log (cả stdout và stderr).
Kết quả: ok khi mã thoát 0; `warnings` = các dòng WARNING/ERROR trong log (định dạng của core/log.py);
`error` = phần cuối log khi lỗi. Mọi chữ đưa ra ngoài (DB, Telegram) đều qua `core.log.redact`.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from core import calendar
from core.config import ROOT_DIR
from core.log import LOG_DIR, redact
from jobs.tasks import Task

JOB_LOG_DIR = LOG_DIR / "jobs"
TAIL_LINES = 15
MAX_NOTE = 3000  # ký tự lưu vào job_runs.error
_LEVEL = re.compile(r"^\S+ \S+ (WARNING|ERROR|CRITICAL)\b")


@dataclass
class Result:
    ok: bool
    returncode: int | None
    seconds: float
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    log_path: Path | None = None

    @property
    def note(self) -> str | None:
        """Nội dung lưu vào job_runs.error: lỗi, hoặc danh sách cảnh báo."""
        if not self.ok:
            return (self.error or "")[-MAX_NOTE:] or None
        if self.warnings:
            return ("Cảnh báo:\n" + "\n".join(self.warnings))[:MAX_NOTE]
        return None


def log_path(task: Task, run_date: date) -> Path:
    return JOB_LOG_DIR / task.name / f"{run_date.isoformat()}_{calendar.now():%H%M%S}.log"


def scan(text: str) -> tuple[list[str], list[str]]:
    """(dòng cảnh báo/lỗi, các dòng cuối) — đã che bí mật."""
    lines = [redact(x) for x in text.splitlines() if x.strip()]
    warnings = [x for x in lines if _LEVEL.match(x)]
    return warnings, lines[-TAIL_LINES:]


def _kill_tree(pid: int) -> None:
    """Dừng tiến trình con và mọi tiến trình cháu (news_pdf có ProcessPool OCR)."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
    else:
        try:
            os.killpg(pid, 9)
        except ProcessLookupError:
            pass


async def run(task: Task, run_date: date, *, python: str = sys.executable, cwd: Path = ROOT_DIR) -> Result:
    path = log_path(task, run_date)
    path.parent.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    kw = {"start_new_session": True} if sys.platform != "win32" else {}
    t0 = time.perf_counter()
    with path.open("wb") as out:
        out.write(f"$ python {' '.join(task.argv(run_date))}\n".encode())
        out.flush()
        proc = await asyncio.create_subprocess_exec(
            python,
            *task.argv(run_date),
            cwd=cwd,
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            **kw,
        )
        try:
            rc = await asyncio.wait_for(proc.wait(), timeout=task.timeout.total_seconds())
            timed_out = False
        except TimeoutError:
            _kill_tree(proc.pid)
            await proc.wait()
            rc, timed_out = proc.returncode, True
        except asyncio.CancelledError:  # tiến trình chính đang dừng: không để tiến trình con mồ côi
            _kill_tree(proc.pid)
            raise
    seconds = time.perf_counter() - t0
    warnings, tail = scan(path.read_text(encoding="utf-8", errors="replace"))
    if timed_out:
        mins = int(task.timeout.total_seconds() // 60)
        error = f"Quá thời gian {mins} phút — đã dừng.\n" + "\n".join(tail)
        return Result(False, rc, seconds, error, warnings, path)
    if rc != 0:
        return Result(False, rc, seconds, f"Mã thoát {rc}.\n" + "\n".join(tail), warnings, path)
    return Result(True, rc, seconds, None, warnings, path)
