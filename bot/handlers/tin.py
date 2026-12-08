"""/tin <mã> — các tin mới nhất của một mã, kèm nguồn, link bài gốc và file PDF."""

from __future__ import annotations

import html
import logging

from telegram import LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from bot import wording
from bot.handlers.gia import not_found_text
from bot.services import market, news

log = logging.getLogger(__name__)

USAGE = "Gõ mã cổ phiếu sau lệnh, ví dụ: <code>/tin FPT</code>"
N_ITEMS = 8
LEGEND = (
    "✅ công bố chính thức trên kênh của Sở giao dịch · "
    "🟢 có tài liệu PDF đúng công ty · "
    "⚪ chưa xác minh (báo chí, không kèm tài liệu)"
)


def _a(url: str, text: str) -> str:
    return f'<a href="{html.escape(url, quote=True)}">{text}</a>'


def news_text(ticker: str, items: list[news.NewsItem]) -> str:
    """Nội dung tin nhắn (HTML), dưới giới hạn 4096 ký tự của Telegram."""
    if not items:
        return f"📰 Chưa có tin nào của <b>{ticker}</b> trong dữ liệu."
    lines = [f"📰 <b>{ticker}</b> — {len(items)} tin mới nhất", ""]
    for it in items:
        title = html.escape(it.title)
        title = _a(it.url, title) if it.url else title
        links = f" · {_a(it.pdf_url, '📎 PDF')}" if it.pdf_url else ""
        lines.append(f"{it.badge} <i>{it.published_at:%d/%m/%Y %H:%M}</i> · {html.escape(it.source)}{links}")
        lines.append(title)
        lines.append("")
    lines += [LEGEND, wording.DISCLAIMER]
    text = "\n".join(lines)
    return text if len(text) <= 4096 else news_text(ticker, items[:-1])


async def tin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not context.args:
        await msg.reply_text(USAGE, parse_mode=ParseMode.HTML)
        return
    text = context.args[0]
    r = market.resolve(text)
    ticker = r.ticker or (text.strip().upper() if news.has_news(text.strip().upper()) else None)
    if ticker is None:
        await msg.reply_text(not_found_text(text, r).replace("/gia ", "/tin "), parse_mode=ParseMode.HTML)
        return
    items = news.latest(ticker, N_ITEMS)
    await msg.reply_text(
        news_text(ticker, items),
        parse_mode=ParseMode.HTML,
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    log.info("tin user=%s ticker=%s", update.effective_user.id if update.effective_user else "?", ticker)
