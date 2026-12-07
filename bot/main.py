"""Khởi động bot Telegram (long polling).

    python -m bot.main

Sau này `app/main.py` sẽ chạy bot cùng lịch jobs trong một tiến trình.
"""

from __future__ import annotations

import logging

from telegram import BotCommand, Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from bot.handlers import gia, start
from core.config import get_settings

log = logging.getLogger(__name__)

COMMANDS = [
    BotCommand("gia", "Giá phiên gần nhất + biểu đồ, ví dụ /gia FPT"),
    BotCommand("help", "Hướng dẫn sử dụng"),
    BotCommand("start", "Giới thiệu"),
]


async def _post_init(app: Application) -> None:
    await app.bot.set_my_commands(COMMANDS)
    me = await app.bot.get_me()
    log.info("Bot @%s đã sẵn sàng", me.username)


async def _unknown(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text("Mình chưa hiểu lệnh này. Gõ /help để xem các lệnh hiện có.")


async def _on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Ghi log lỗi, trả lời người dùng ngắn gọn — không lộ chi tiết kỹ thuật."""
    user = update.effective_user.id if isinstance(update, Update) and update.effective_user else "?"
    log.error("Lỗi khi xử lý (user=%s)", user, exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        await update.effective_message.reply_text("⚠️ Có lỗi xảy ra, bạn thử lại sau ít phút nhé.")


def build_app(token: str) -> Application:
    app = Application.builder().token(token).post_init(_post_init).build()
    app.add_handler(CommandHandler("start", start.start))
    app.add_handler(CommandHandler("help", start.help_))
    app.add_handler(CommandHandler("gia", gia.gia))
    app.add_handler(MessageHandler(filters.COMMAND, _unknown))
    app.add_error_handler(_on_error)
    return app


def main() -> None:
    from core.log import setup_logging

    setup_logging()
    token = get_settings().telegram_bot_token
    if token is None or not token.get_secret_value():
        raise SystemExit("Thiếu TELEGRAM_BOT_TOKEN trong .env (lấy từ @BotFather).")
    build_app(token.get_secret_value()).run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
