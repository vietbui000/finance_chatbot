"""/giaithich <thuật ngữ> và nút “📖 Giải thích thuật ngữ” dưới các tin nhắn có thuật ngữ."""

from __future__ import annotations

import html
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from bot import glossary

log = logging.getLogger(__name__)

CALLBACK_PREFIX = "gt:"
MAX_LEN = 4096


def term_text(t: glossary.Term) -> str:
    return f"📖 <b>{html.escape(t.title)}</b>\n\n{html.escape(t.text)}"


def list_text() -> str:
    lines = ["📖 <b>Thuật ngữ có thể tra</b> — gõ <code>/giaithich</code> kèm tên, ví dụ <code>/giaithich P/E</code>"]
    for cat, terms in glossary.by_category().items():
        lines += ["", f"<b>{cat}</b>", ", ".join(html.escape(t.title) for t in terms)]
    lines += ["", "Gõ không dấu cũng được: <code>/giaithich gia tran</code>"]
    return "\n".join(lines)


def not_found_text(query: str) -> str:
    q = html.escape(query.strip())
    sugg = glossary.suggest(query)
    if sugg:
        return f"Chưa có thuật ngữ “{q}”. Có phải bạn muốn: " + ", ".join(
            f"<code>/giaithich {html.escape(t.title)}</code>" for t in sugg
        )
    return f"Chưa có thuật ngữ “{q}”. Gõ /giaithich để xem danh sách."


def explain_button(keys: list[str]) -> InlineKeyboardMarkup | None:
    """Nút giải thích cho các thuật ngữ `keys` (bỏ key không có trong từ điển)."""
    keys = [k for k in dict.fromkeys(keys) if glossary.get(k)]
    if not keys:
        return None
    data = CALLBACK_PREFIX + ",".join(keys)
    while len(data.encode()) > 64 and keys:  # giới hạn callback_data của Telegram
        keys = keys[:-1]
        data = CALLBACK_PREFIX + ",".join(keys)
    return InlineKeyboardMarkup([[InlineKeyboardButton("📖 Giải thích thuật ngữ", callback_data=data)]])


def terms_text(keys: list[str]) -> str:
    """Giải thích nhiều thuật ngữ trong một tin nhắn, cắt bớt nếu quá dài."""
    parts = []
    for k in keys:
        t = glossary.get(k)
        if t:
            parts.append(f"<b>{html.escape(t.title)}</b>\n{html.escape(t.text)}")
    text = "📖 <b>Giải thích thuật ngữ</b>\n\n" + "\n\n".join(parts)
    while len(text) > MAX_LEN and parts:
        parts.pop()
        text = "📖 <b>Giải thích thuật ngữ</b>\n\n" + "\n\n".join(parts)
    return text


async def giaithich(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    query = " ".join(context.args or [])
    if not query.strip():
        await msg.reply_text(list_text(), parse_mode=ParseMode.HTML)
        return
    t = glossary.lookup(query)
    reply = term_text(t) if t else not_found_text(query)
    await msg.reply_text(reply, parse_mode=ParseMode.HTML)
    log.info(
        "giaithich user=%s query=%r found=%s",
        update.effective_user.id if update.effective_user else "?",
        query[:50],
        t.key if t else None,
    )


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    await q.answer()
    keys = (q.data or "").removeprefix(CALLBACK_PREFIX).split(",")
    await q.message.reply_text(terms_text(keys), parse_mode=ParseMode.HTML)
