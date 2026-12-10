"""Gửi tóm tắt thị trường cho người đăng ký — task `send_market_summary` (17:15, sau `build_market`).

    python -m bot.broadcast market_summary [--date YYYY-MM-DD] [--dry-run]

Chỉ gửi khi dữ liệu thị trường là của đúng phiên `--date` và hôm nay vẫn là ngày đó: chạy bù sáng hôm sau thì bỏ qua
(tin tóm tắt cũ dễ gây hiểu nhầm). Người dùng đã chặn bot → tự huỷ đăng ký.
Telegram giới hạn ~30 tin/giây → gửi tối đa 20 tin/giây.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import date

from telegram import Bot
from telegram.constants import ParseMode
from telegram.error import Forbidden, RetryAfter, TelegramError

from bot.handlers.thitruong import UNSUB_HINT, summary_text
from bot.services import market_summary as MS
from bot.services import users as U
from core import calendar
from core.config import get_settings

log = logging.getLogger(__name__)

PER_SECOND = 20


async def send_all(bot, chat_ids: list[int], text: str) -> dict[str, int]:
    """Gửi `text` cho từng người; trả về số đã gửi / bị chặn / lỗi."""
    stats = {"sent": 0, "blocked": 0, "failed": 0}
    for i, cid in enumerate(chat_ids):
        for attempt in range(2):
            try:
                await bot.send_message(chat_id=cid, text=text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
                stats["sent"] += 1
                break
            except RetryAfter as e:
                await asyncio.sleep(float(getattr(e, "retry_after", 5)) + 1)
                if attempt:
                    stats["failed"] += 1
            except Forbidden:
                stats["blocked"] += 1
                U.set_setting(cid, U.MARKET_SUMMARY, None)
                log.info("Người dùng %s đã chặn bot → huỷ đăng ký", cid)
                break
            except TelegramError:
                stats["failed"] += 1
                log.warning("Không gửi được cho %s", cid, exc_info=True)
                break
        if (i + 1) % PER_SECOND == 0:
            await asyncio.sleep(1)
    return stats


def should_send(summary: MS.MarketSummary | None, run_date: date, today: date) -> str | None:
    """Lý do không gửi, hoặc None nếu gửi được."""
    # Chạy bù sang ngày khác xét trước: khi đó dữ liệu thường đã là phiên mới hơn — bình thường, không phải lỗi dữ liệu.
    if today != run_date:
        return f"đã qua ngày {run_date} — không gửi tóm tắt cũ"
    if summary is None:
        return "chưa có dữ liệu thị trường"
    if summary.date != run_date:
        return f"dữ liệu thị trường là phiên {summary.date}, không phải {run_date}"
    return None


async def market_summary(run_date: date, dry_run: bool = False) -> dict[str, int]:
    from core.storage import get_storage

    s = MS.build(get_storage())
    why = should_send(s, run_date, calendar.now().date())
    if why:
        # Chạy bù hôm sau là bình thường (INFO); thiếu dữ liệu đúng phiên thì báo admin (WARNING)
        (log.info if why.startswith("đã qua") else log.warning)("Không gửi tóm tắt thị trường: %s", why)
        return {}
    ids = U.subscribers(U.MARKET_SUMMARY)
    text = summary_text(s, UNSUB_HINT)
    if dry_run or not ids:
        log.info("Tóm tắt thị trường: %d người đăng ký%s", len(ids), " (thử, không gửi)" if dry_run else "")
        sys.stdout.write(text + "\n")
        return {"subscribers": len(ids)}
    token = get_settings().telegram_bot_token
    if token is None or not token.get_secret_value():
        raise SystemExit("Thiếu TELEGRAM_BOT_TOKEN")
    async with Bot(token.get_secret_value()) as bot:
        stats = await send_all(bot, ids, text)
    log.info("Tóm tắt thị trường %s: %s", run_date, stats)
    if stats["failed"]:
        log.warning("%d tin tóm tắt gửi lỗi", stats["failed"])
    return stats


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["market_summary"])
    ap.add_argument("--date", type=date.fromisoformat, help="Phiên cần gửi (mặc định hôm nay)")
    ap.add_argument("--dry-run", action="store_true", help="Chỉ in tin, không gửi")
    args = ap.parse_args(argv)
    setup_logging(to_file=False)
    asyncio.run(market_summary(args.date or calendar.now().date(), args.dry_run))


if __name__ == "__main__":
    main()
