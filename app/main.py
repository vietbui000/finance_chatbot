"""Tiến trình chính (ARCHITECTURE §2.3): bot Telegram + lịch task cuối ngày, chung một vòng lặp asyncio.

    python -m app.main               # bot + lịch
    python -m app.main --only bot    # chỉ bot
    python -m app.main --only jobs   # chỉ lịch (không cần token bot; có token thì vẫn nhắn admin khi lỗi)

Task chạy trong tiến trình con (jobs/runner.py) nên bot không bị đứng khi OCR hay tải dữ liệu.
Khởi động lại sau khi máy tắt: lịch tự chạy bù task đã lỡ (jobs/scheduler.py). Tự khởi động cùng Windows:
scripts/windows/README.md.
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from core.config import get_settings

log = logging.getLogger(__name__)


def run_all() -> None:
    from telegram import Update

    from bot.main import build_app
    from jobs import notify, scheduler

    token = get_settings().telegram_bot_token
    if token is None or not token.get_secret_value():
        raise SystemExit("Thiếu TELEGRAM_BOT_TOKEN trong .env — hoặc chạy `--only jobs`.")
    app = build_app(token.get_secret_value())
    holder: dict[str, asyncio.Task] = {}
    bot_init = app.post_init

    async def post_init(a) -> None:
        if bot_init:
            await bot_init(a)
        # Không dùng app.create_task: Application chờ các task đó khi dừng, mà vòng lặp lịch chạy mãi
        holder["jobs"] = asyncio.create_task(scheduler.loop(notify.bot_notifier(a.bot)), name="jobs")

    async def post_stop(a) -> None:
        t = holder.get("jobs")
        if t:
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass

    app.post_init = post_init
    app.post_stop = post_stop
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


def run_jobs() -> None:
    from jobs import notify, scheduler

    try:
        asyncio.run(scheduler.loop(notify.admin_notifier()))
    except KeyboardInterrupt:
        log.info("Dừng lịch")


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", choices=["bot", "jobs"])
    args = ap.parse_args(argv)
    setup_logging()
    if args.only == "bot":
        from bot.main import main as bot_main

        bot_main()
    elif args.only == "jobs":
        run_jobs()
    else:
        run_all()


if __name__ == "__main__":
    main()
