"""Khởi động bot Telegram (long polling).

    python -m bot.main

Chạy bot cùng lịch task cuối ngày trong một tiến trình: `python -m app.main`.
"""

from __future__ import annotations

import logging

from telegram import BotCommand, Update
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from bot.handlers import (
    bctc,
    danhmuc,
    gia,
    giaithich,
    kiemtra,
    kythuat,
    start,
    tacdong,
    thitruong,
    tin,
    tongquan,
    trangthai,
    xephang,
    xoadulieu,
)
from bot.ratelimit import RateLimiter
from core.config import get_settings

log = logging.getLogger(__name__)

limiter = RateLimiter(limit=10, window=60)

COMMANDS = [
    BotCommand("tongquan", "Thẻ tổng quan: xu hướng, rủi ro, tin, định giá — ví dụ /tongquan FPT"),
    BotCommand("kiemtra", "Kiểm tra rủi ro một mã ✅/⚠️/❌, ví dụ /kiemtra FPT"),
    BotCommand("thitruong", "Thị trường chung: xu hướng, độ rộng, ngành mạnh/yếu"),
    BotCommand("xephang", "Xếp hạng thử nghiệm: top 10 mã theo yếu tố đã kiểm chứng"),
    BotCommand("danhmuc", "Danh mục tự nhập: tỉ trọng, mức lỗ tháng xấu, đa dạng hoá"),
    BotCommand("gia", "Giá phiên gần nhất + biểu đồ, ví dụ /gia FPT"),
    BotCommand("tin", "Tin mới nhất của một mã, ví dụ /tin FPT"),
    BotCommand("tacdong", "Giá phản ứng thế nào với tin gần đây, ví dụ /tacdong FPT"),
    BotCommand("bctc", "Báo cáo tài chính quý gần nhất, ví dụ /bctc FPT"),
    BotCommand("kythuat", "Chỉ báo kỹ thuật diễn giải bằng lời, ví dụ /kythuat FPT"),
    BotCommand("giaithich", "Giải thích thuật ngữ, ví dụ /giaithich P/E"),
    BotCommand("xoadulieu", "Xoá mọi dữ liệu bot lưu về bạn"),
    BotCommand("help", "Hướng dẫn sử dụng"),
    BotCommand("start", "Giới thiệu"),
]


async def _post_init(app: Application) -> None:
    await app.bot.set_my_commands(COMMANDS)
    me = await app.bot.get_me()
    log.info("Bot @%s đã sẵn sàng", me.username)


async def _throttle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Chạy trước mọi handler (group -1): chặn người gửi quá ~10 lệnh/phút. Admin không bị giới hạn."""
    user = update.effective_user
    if user is None or user.id in get_settings().telegram_admin_ids:
        return
    if limiter.allow(user.id):
        return
    if limiter.should_warn(user.id) and update.effective_message:
        wait = int(limiter.retry_after(user.id)) + 1
        await update.effective_message.reply_text(f"⏳ Bạn gửi hơi nhanh, thử lại sau khoảng {wait} giây nhé.")
    log.info("Chặn tạm user=%s do gửi quá nhanh", user.id)
    raise ApplicationHandlerStop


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
    app.add_handler(TypeHandler(Update, _throttle), group=-1)
    app.add_handler(CommandHandler("start", start.start))
    app.add_handler(CommandHandler("help", start.help_))
    app.add_handler(CommandHandler("tongquan", tongquan.tongquan))
    app.add_handler(CommandHandler("kiemtra", kiemtra.kiemtra))
    app.add_handler(CommandHandler("thitruong", thitruong.thitruong))
    app.add_handler(CommandHandler("xephang", xephang.xephang))
    app.add_handler(CommandHandler("danhmuc", danhmuc.danhmuc))
    app.add_handler(CommandHandler("xoadulieu", xoadulieu.xoadulieu))
    app.add_handler(CommandHandler("gia", gia.gia))
    app.add_handler(CommandHandler("tin", tin.tin))
    app.add_handler(CommandHandler("tacdong", tacdong.tacdong))
    app.add_handler(CommandHandler("bctc", bctc.bctc))
    app.add_handler(CommandHandler("kythuat", kythuat.kythuat))
    app.add_handler(CommandHandler("giaithich", giaithich.giaithich))
    app.add_handler(CommandHandler("trangthai", trangthai.trangthai))  # chỉ admin, không hiện trong menu
    app.add_handler(CallbackQueryHandler(giaithich.on_button, pattern=f"^{giaithich.CALLBACK_PREFIX}"))
    app.add_handler(CallbackQueryHandler(xoadulieu.on_button, pattern=f"^{xoadulieu.CALLBACK_PREFIX}"))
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
