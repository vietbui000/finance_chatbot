"""Nhắn admin qua Telegram (TELEGRAM_ADMIN_IDS) — dùng cho lỗi task, cảnh báo vận hành.

Trong `app.main` dùng chính bot đang chạy (`bot_notifier(app.bot)`); chạy riêng (`jobs.run`) thì tạo Bot từ token.
Không có token / admin → chỉ ghi log.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from core.config import get_settings
from core.log import redact

log = logging.getLogger(__name__)

LIMIT = 4000  # giới hạn 4096 ký tự / tin nhắn Telegram

Notify = Callable[[str], Awaitable[None]]


def clip(text: str) -> str:
    text = redact(text)
    return text if len(text) <= LIMIT else text[: LIMIT - 20] + "\n… (đã cắt bớt)"


def bot_notifier(bot, admin_ids: list[int] | None = None) -> Notify:
    """`bot`: telegram.Bot (hoặc vật có `send_message(chat_id, text)`)."""
    ids = list(admin_ids if admin_ids is not None else get_settings().telegram_admin_ids)

    async def send(text: str) -> None:
        msg = clip(text)
        log.info("Nhắn admin: %s", msg.splitlines()[0] if msg else "")
        for chat_id in ids:
            try:
                await bot.send_message(chat_id=chat_id, text=msg, disable_web_page_preview=True)
            except Exception:
                log.exception("Không gửi được cho admin %s", chat_id)

    return send


def admin_notifier() -> Notify:
    """Notifier dùng token trong .env; thiếu cấu hình thì chỉ ghi log."""
    s = get_settings()
    token = s.telegram_bot_token.get_secret_value() if s.telegram_bot_token else ""
    if not token or not s.telegram_admin_ids:

        async def log_only(text: str) -> None:
            log.warning("(chưa cấu hình Telegram admin) %s", clip(text))

        return log_only
    from telegram import Bot

    bot = Bot(token)
    send = bot_notifier(bot, s.telegram_admin_ids)

    async def with_session(text: str) -> None:
        async with bot:  # mở/đóng phiên HTTP của Bot cho mỗi lần gửi (chạy ngoài Application)
            await send(text)

    return with_session
