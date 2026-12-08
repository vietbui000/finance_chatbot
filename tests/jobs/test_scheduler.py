import asyncio
from datetime import date, datetime, time, timedelta

import pytest

from bot.handlers import trangthai
from bot.services import status as ST
from core.calendar import TZ
from core.db import get_engine
from jobs import runner
from jobs import runs as R
from jobs import scheduler as S
from jobs.tasks import BY_NAME, TASKS, Task, validate

# Thứ Hai 07/12/2026 … Chủ nhật 13/12/2026 (không có ngày nghỉ lễ)
MON, TUE, SAT = date(2026, 12, 7), date(2026, 12, 8), date(2026, 12, 12)


def at(d: date, hh: int, mm: int = 0) -> datetime:
    return datetime.combine(d, time(hh, mm), tzinfo=TZ)


PRICES = Task("prices", "x", time(15, 30))
REBUILD = Task("rebuild", "x", time(15, 30), after=("prices",))
NEWS = Task("news", "x", time(16, 0))
BACKUP = Task("backup", "x", time(23, 0), days="daily")
WEEKLY = Task("weekly", "x", time(2, 0), days="sat")
ALL = (PRICES, REBUILD, NEWS, BACKUP, WEEKLY)

_ids = iter(range(1, 10_000))


def run(task, d, status, start, end=None, error=None):
    return R.Run(next(_ids), task, d, start, end or start + timedelta(minutes=5), status, error)


def names(due):
    return [(t.name, d) for t, d in due]


# ---------------------------------------------------------------- danh sách task


def test_task_list_is_valid():
    validate()
    assert {"update_prices", "rebuild_unadjusted", "update_news", "extract_news_pdf", "backup"} <= set(BY_NAME)
    assert BY_NAME["extract_news_pdf"].argv(TUE) == ["-m", "pipelines.news_pdf", "run", "--since", "2026-12-01"]
    assert BY_NAME["update_prices"].argv(TUE)[:3] == ["-m", "pipelines.prices", "--group"]
    with pytest.raises(ValueError):
        validate((PRICES, Task("bad", "x", time(1), days="daily", after=("prices",))))  # khác lịch
    with pytest.raises(ValueError):
        Task("bad", "x", time(1), days="someday")


def test_every_task_module_exists():
    import importlib.util

    for t in TASKS:
        assert importlib.util.find_spec(t.module) is not None, t.module


# ---------------------------------------------------------------- lịch


def test_last_and_next_occurrence():
    assert S.last_occurrence(PRICES, at(TUE, 15, 29)) == (MON, at(MON, 15, 30))  # chưa tới giờ hôm nay
    assert S.last_occurrence(PRICES, at(TUE, 15, 30)) == (TUE, at(TUE, 15, 30))
    assert S.last_occurrence(PRICES, at(SAT, 10)) == (date(2026, 12, 11), at(date(2026, 12, 11), 15, 30))
    assert S.last_occurrence(WEEKLY, at(TUE, 9)) == (date(2026, 12, 5), at(date(2026, 12, 5), 2))
    assert S.last_occurrence(BACKUP, at(SAT, 23, 30))[0] == SAT
    assert S.next_occurrence(PRICES, at(date(2026, 12, 11), 16)) == at(date(2026, 12, 14), 15, 30)  # qua cuối tuần


def test_catch_up_runs_only_latest_missed_occurrence():
    # Máy tắt từ thứ Sáu tuần trước, bật lại sáng thứ Ba: chạy bù giá phiên thứ Hai, một lần
    due = S.due(at(TUE, 8), [], ALL)
    assert names(due) == [("prices", MON), ("news", MON), ("backup", date(2026, 12, 7)), ("weekly", date(2026, 12, 5))]


def test_dependencies_done_and_running():
    h = [run("prices", TUE, R.DONE, at(TUE, 15, 30))]
    assert ("rebuild", TUE) in names(S.due(at(TUE, 16), h, ALL))
    assert ("prices", TUE) not in names(S.due(at(TUE, 16), h, ALL))
    h = [run("prices", TUE, R.RUNNING, at(TUE, 15, 30), end=None)]
    h[0] = R.Run(h[0].id, "prices", TUE, at(TUE, 15, 30), None, R.RUNNING, None)
    due = names(S.due(at(TUE, 16), h, ALL))
    assert ("prices", TUE) not in due and ("rebuild", TUE) not in due  # chờ task trước


def test_retry_after_delay_then_give_up():
    f1 = run("prices", TUE, R.FAILED, at(TUE, 15, 30), at(TUE, 15, 35), "x")
    assert ("prices", TUE) not in names(S.due(at(TUE, 15, 40), [f1], ALL))  # chưa đủ 15 phút
    assert ("prices", TUE) in names(S.due(at(TUE, 15, 51), [f1], ALL))
    fails = [run("prices", TUE, R.FAILED, at(TUE, 15 + k, 30), at(TUE, 15 + k, 35)) for k in range(S.MAX_ATTEMPTS)]
    assert ("prices", TUE) not in names(S.due(at(TUE, 20), fails, ALL))


def test_daily_before_weekly_and_by_time():
    due = names(S.due(at(SAT, 23, 30), [], ALL))
    assert due[-1] == ("weekly", SAT) and due.index(("prices", date(2026, 12, 11))) < due.index(("backup", SAT))


# ---------------------------------------------------------------- job_runs


def test_runs_roundtrip_and_interrupted():
    eng = get_engine()
    rid = R.start("prices", TUE, at(TUE, 15, 30), engine=eng)
    R.start("news", TUE, at(TUE, 16), engine=eng)
    R.finish(rid, R.DONE, None, at(TUE, 15, 40), engine=eng)
    assert R.mark_interrupted(at(TUE, 17), engine=eng) == 1
    rows = R.recent(MON, engine=eng)
    assert [(r.task, r.status) for r in rows] == [("prices", R.DONE), ("news", R.FAILED)]
    assert rows[0].seconds == 600 and rows[0].started_at.tzinfo is not None
    assert rows[1].error == R.INTERRUPTED
    assert R.recent(SAT, engine=eng) == []
    with pytest.raises(ValueError):
        R.finish(rid, R.RUNNING)


# ---------------------------------------------------------------- chạy tiến trình con thật


def fake(mode: str, timeout=timedelta(seconds=60)) -> Task:
    return Task(f"fake_{mode}", "tests.jobs.fake_task", time(15), args=(mode,), timeout=timeout)


def test_runner_ok_warn_fail_and_log_file(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "JOB_LOG_DIR", tmp_path)
    ok = asyncio.run(runner.run(fake("ok"), TUE))
    assert ok.ok and ok.warnings == [] and ok.note is None
    assert "Xong" in ok.log_path.read_text(encoding="utf-8") and ok.log_path.parent == tmp_path / "fake_ok"
    warn = asyncio.run(runner.run(fake("warn"), TUE))
    assert warn.ok and len(warn.warnings) == 1 and "AAA, BBB" in warn.note
    bad = asyncio.run(runner.run(fake("fail"), TUE))
    assert not bad.ok and bad.returncode != 0 and "hỏng rồi" in bad.error


def test_runner_redacts_secrets_in_tracebacks(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "JOB_LOG_DIR", tmp_path)
    bad = asyncio.run(runner.run(fake("secret"), TUE))
    assert "hunter2" not in bad.error and "ABCdefGHI" not in bad.error


def test_runner_timeout_kills_process(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "JOB_LOG_DIR", tmp_path)
    res = asyncio.run(runner.run(fake("sleep", timeout=timedelta(seconds=3)), TUE))
    assert not res.ok and "Quá thời gian" in res.error and res.seconds < 20


# ---------------------------------------------------------------- một vòng của lịch


def test_tick_runs_in_dependency_order_records_and_notifies(monkeypatch):
    calls, sent = [], []

    async def fake_run(task, run_date):
        calls.append(task.name)
        if task.name == "news":
            return runner.Result(False, 1, 1.0, "Mã thoát 1.\nboom")
        warnings = ["2026 WARNING x: thiếu 2 mã"] if task.name == "rebuild" else []
        return runner.Result(True, 0, 1.0, None, warnings)

    async def notify(text):
        sent.append(text)

    monkeypatch.setattr(runner, "run", fake_run)
    eng = get_engine()
    ran = asyncio.run(S.tick(at(TUE, 16, 30), notify, eng, tasks=(PRICES, REBUILD, NEWS)))
    assert calls == ["prices", "rebuild", "news"] and ran == [
        "prices@2026-12-08",
        "rebuild@2026-12-08",
        "news@2026-12-08",
    ]
    assert len(sent) == 2 and "cảnh báo" in sent[0] and "❌ news" in sent[1] and "lần 1/3" in sent[1]
    # Vòng sau trong vòng 15 phút: không chạy lại; sau đó thử lại task lỗi
    assert asyncio.run(S.tick(at(TUE, 16, 31), notify, eng, tasks=(PRICES, REBUILD, NEWS))) == []
    rows = ST.collect(at(TUE, 16, 31), R.recent(MON, engine=eng))
    assert {r.task.name: r.status for r in rows}["update_prices"] == ST.WAITING  # bảng thật, chưa chạy


def test_tick_gives_up_after_max_attempts(monkeypatch):
    sent = []

    async def always_fail(task, run_date):
        return runner.Result(False, 1, 1.0, "boom")

    async def notify(text):
        sent.append(text)

    monkeypatch.setattr(runner, "run", always_fail)
    eng = get_engine()
    for k in range(S.MAX_ATTEMPTS + 1):
        asyncio.run(S.tick(at(TUE, 16) + k * (S.RETRY_DELAY + timedelta(minutes=1)), notify, eng, tasks=(PRICES,)))
    assert len(sent) == S.MAX_ATTEMPTS and "bỏ cuộc" in sent[-1]


# ---------------------------------------------------------------- /trangthai


def test_status_text_for_admin():
    h = [
        run("update_prices", TUE, R.DONE, at(TUE, 15, 30), at(TUE, 15, 52)),
        run("update_news", TUE, R.FAILED, at(TUE, 16), at(TUE, 16, 1), "Mã thoát 1.\nTimeout <SSI>"),
    ]
    rows = ST.collect(at(TUE, 16, 5), h)
    by = {r.task.name: r for r in rows}
    assert by["update_prices"].status == ST.DONE and by["rebuild_unadjusted"].status == ST.WAITING
    assert by["update_news"].status == ST.FAILED and by["extract_news_pdf"].status == ST.BLOCKED
    assert by["update_indices"].status == ST.WAITING and ST.problems(rows) == [by["update_news"]]
    text = trangthai.status_text(rows)
    assert "✅ <code>update_prices</code> — 08/12, xong lúc 08/12 15:52 · 22p00" in text
    assert "Mã thoát 1." in text and "&lt;SSI&gt;" not in text  # chỉ dòng đầu của lỗi
    assert len(text) < 4096  # vừa một tin nhắn
