"""Lịch chạy task cuối ngày (ARCHITECTURE §5.2) — vòng lặp asyncio, mỗi phút xem task nào đến hạn.

Không dùng APScheduler: phần khó là **chạy bù** sau khi máy tắt, và phần đó cần trạng thái trong `job_runs` chứ
không phải bộ hẹn giờ. Luật cho mỗi task:

1. Lấy **lần chạy theo lịch gần nhất** đã qua (trong 7 ngày). Chỉ lần gần nhất: máy tắt 3 ngày thì giá chỉ tải
   một lần (pipeline tự lấy bù cả khoảng thiếu), không chạy 3 lần.
2. Đến hạn khi lần đó chưa `done`, không đang chạy, các task trong `after` đã `done` cùng run_date,
   chưa lỗi quá MAX_ATTEMPTS lần, và lần lỗi trước đã cách RETRY_DELAY.
3. Chạy **lần lượt từng task** (tôn trọng giới hạn request của nguồn, không tranh CPU với OCR); task hằng ngày
   trước task hằng tuần, theo giờ lịch.

Task lỗi → nhắn admin; lỗi lần cuối → nhắn "đã bỏ cuộc, cần xem tay". Task xong nhưng log có WARNING → nhắn tóm tắt.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from core import calendar
from jobs import runner
from jobs import runs as R
from jobs.tasks import TASKS, WEEKDAYS, Task

log = logging.getLogger(__name__)

LOOKBACK_DAYS = 7
MAX_ATTEMPTS = 3
RETRY_DELAY = timedelta(minutes=15)
TICK_SECONDS = 60

Notify = Callable[[str], Awaitable[None]]


def runs_on(task: Task, d: date) -> bool:
    if task.days == "trading":
        return calendar.is_trading_day(d)
    if task.days == "daily":
        return True
    return d.weekday() == WEEKDAYS.index(task.days)


def last_occurrence(task: Task, now: datetime) -> tuple[date, datetime] | None:
    """(run_date, giờ theo lịch) của lần chạy theo lịch gần nhất ≤ now, trong LOOKBACK_DAYS ngày."""
    now = calendar.to_vn(now)
    for back in range(LOOKBACK_DAYS + 1):
        d = now.date() - timedelta(days=back)
        at = datetime.combine(d, task.at, tzinfo=calendar.TZ)
        if at <= now and runs_on(task, d):
            return d, at
    return None


def next_occurrence(task: Task, now: datetime) -> datetime | None:
    now = calendar.to_vn(now)
    for ahead in range(LOOKBACK_DAYS + 30):
        d = now.date() + timedelta(days=ahead)
        at = datetime.combine(d, task.at, tzinfo=calendar.TZ)
        if at > now and runs_on(task, d):
            return at
    return None


@dataclass(frozen=True)
class State:
    """Trạng thái của một task cho một run_date, tính từ các dòng job_runs."""

    task: str
    run_date: date
    runs: tuple[R.Run, ...]

    @property
    def done(self) -> bool:
        return any(r.status == R.DONE for r in self.runs)

    @property
    def running(self) -> bool:
        return any(r.status == R.RUNNING for r in self.runs)

    @property
    def failures(self) -> int:
        return sum(r.status == R.FAILED for r in self.runs)

    @property
    def last(self) -> R.Run | None:
        return self.runs[-1] if self.runs else None


def state(task: str, run_date: date, history: Iterable[R.Run]) -> State:
    return State(task, run_date, tuple(r for r in history if r.task == task and r.run_date == run_date))


def due(now: datetime, history: list[R.Run], tasks: Iterable[Task] = TASKS) -> list[tuple[Task, date]]:
    """Các (task, run_date) cần chạy bây giờ, theo thứ tự ưu tiên."""
    out = []
    for t in tasks:
        occ = last_occurrence(t, now)
        if occ is None:
            continue
        d, at = occ
        st = state(t.name, d, history)
        if st.done or st.running or st.failures >= MAX_ATTEMPTS:
            continue
        last = st.last
        if last is not None and last.finished_at and now - last.finished_at < RETRY_DELAY:
            continue
        if not all(state(dep, d, history).done for dep in t.after):
            continue
        out.append((t, d, at))
    out.sort(key=lambda x: (x[0].weekly, x[2], x[0].name))
    return [(t, d) for t, d, _ in out]


# ---------------------------------------------------------------- chạy


def _message(task: Task, run_date: date, res: runner.Result, failures: int) -> str | None:
    head = f"{task.name} ({run_date:%d/%m})"
    if res.ok and not res.warnings:
        return None
    if res.ok:
        lines = "\n".join(res.warnings[:5])
        more = f"\n… và {len(res.warnings) - 5} dòng nữa" if len(res.warnings) > 5 else ""
        return f"⚠️ {head} xong nhưng có {len(res.warnings)} cảnh báo:\n{lines}{more}\nLog: {res.log_path}"
    final = failures >= MAX_ATTEMPTS
    tail = (
        f"đã thử {failures} lần, bỏ cuộc — cần xem tay"
        if final
        else (f"lần {failures}/{MAX_ATTEMPTS}, sẽ thử lại sau {int(RETRY_DELAY.total_seconds() // 60)} phút")
    )
    return f"❌ {head} lỗi ({tail}):\n{res.error}\nLog: {res.log_path}"


async def run_task(
    task: Task, run_date: date, notify: Notify | None = None, engine=None, now: datetime | None = None
) -> runner.Result:
    """Chạy một task (ghi job_runs, nhắn admin nếu lỗi/cảnh báo). `now`: giờ giả lập (test), mặc định đồng hồ thật."""
    run_id = await asyncio.to_thread(R.start, task.name, run_date, now, engine=engine)
    log.info("Bắt đầu %s (run_date %s)", task.name, run_date)
    try:
        res = await runner.run(task, run_date)
    except Exception as e:  # lỗi của chính bộ chạy (không khởi động được tiến trình…)
        res = runner.Result(ok=False, returncode=None, seconds=0.0, error=f"{type(e).__name__}: {e}")
    end = now + timedelta(seconds=res.seconds) if now else None
    await asyncio.to_thread(R.finish, run_id, R.DONE if res.ok else R.FAILED, res.note, end, engine=engine)
    log.info(
        "%s %s sau %.0f s%s",
        task.name,
        "xong" if res.ok else "LỖI",
        res.seconds,
        f" — {len(res.warnings)} cảnh báo" if res.warnings else "",
    )
    failures = state(task.name, run_date, await asyncio.to_thread(R.recent, run_date, engine=engine)).failures
    msg = _message(task, run_date, res, failures)
    if msg and notify:
        try:
            await notify(msg)
        except Exception:
            log.exception("Không gửi được tin nhắn cho admin")
    return res


async def tick(
    now: datetime | None = None, notify: Notify | None = None, engine=None, tasks: Iterable[Task] = TASKS
) -> list[str]:
    """Một vòng: chạy lần lượt mọi task đến hạn (tính lại sau mỗi task vì task sau có thể phụ thuộc task trước)."""
    ran: list[str] = []
    tasks = list(tasks)
    while True:
        now_ = now or calendar.now()
        history = await asyncio.to_thread(R.recent, now_.date() - timedelta(days=LOOKBACK_DAYS + 1), engine=engine)
        todo = [(t, d) for t, d in due(now_, history, tasks) if f"{t.name}@{d}" not in ran]
        if not todo:
            return ran
        t, d = todo[0]
        await run_task(t, d, notify, engine, now)
        ran.append(f"{t.name}@{d}")


async def loop(notify: Notify | None = None, engine=None, tick_seconds: int = TICK_SECONDS) -> None:
    """Chạy mãi: lúc khởi động đánh dấu lần chạy bị ngắt, rồi mỗi phút một vòng."""
    n = await asyncio.to_thread(R.mark_interrupted, engine=engine)
    if n:
        log.warning("%d task bị ngắt ở lần chạy trước → tính là lỗi, sẽ chạy lại", n)
        if notify:
            await notify(f"⚠️ {n} task bị ngắt giữa chừng ở lần chạy trước (máy tắt / tiến trình dừng) — sẽ chạy lại.")
    log.info("Lịch cuối ngày đã bật: %d task", len(TASKS))
    while True:
        try:
            await tick(notify=notify, engine=engine)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Lỗi vòng lặp lịch")
        await asyncio.sleep(tick_seconds)
