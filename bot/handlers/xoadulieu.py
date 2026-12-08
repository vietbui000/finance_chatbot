"""/xoadulieu — xoá toàn bộ dữ liệu người dùng (ARCHITECTURE §10.2), có bước xác nhận bằng nút."""

from __future__ import annotations

import asyncio
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from bot.services import users as U

log = logging.getLogger(__name__)

CALLBACK_PREFIX = "xdl:"
CONFIRM, CANCEL = CALLBACK_PREFIX + "yes", CALLBACK_PREFIX + "no"


def describe(n: dict[str, int]) -> str:
    parts = []
    if n.get("portfolio"):
        parts.append(f"danh mục ({n['portfolio']} mã)")
    if n.get("watchlist"):
        parts.append(f"danh sách theo dõi ({n['watchlist']} mã)")
    if n.get("alerts"):
        parts.append(f"lịch sử cảnh báo đã gửi ({n['alerts']})")
    parts.append("cài đặt (đăng ký tóm tắt thị trường…)")
    return ", ".join(parts)


async def xoadulieu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    uid = update.effective_user.id if update.effective_user else None
    if uid is None:
        return
    n = await asyncio.to_thread(U.data_summary, uid)
    if not any(n.values()):
        await msg.reply_text("Bot không lưu dữ liệu nào của bạn.")
        return
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🗑 Xoá hết", callback_data=CONFIRM), InlineKeyboardButton("Huỷ", callback_data=CANCEL)]]
    )
    await msg.reply_text(
        f"Bot đang lưu: {describe(n)}.\nXoá toàn bộ? Không khôi phục được.",
        reply_markup=kb,
    )


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if q.data != CONFIRM:
        await q.edit_message_text("Đã huỷ, dữ liệu giữ nguyên.")
        return
    deleted = await asyncio.to_thread(U.delete_user, uid)
    log.info("xoadulieu user=%s deleted=%s", uid, deleted)
    await q.edit_message_text("✅ Đã xoá toàn bộ dữ liệu của bạn." if deleted else "Không còn dữ liệu nào để xoá.")
