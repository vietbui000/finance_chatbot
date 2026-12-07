"""/gia <mã> — giá phiên gần nhất + biểu đồ nến 3 tháng."""

from __future__ import annotations

import asyncio
import html
import logging

from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from bot import charts, wording
from bot import formatting as f
from bot.services import market

log = logging.getLogger(__name__)

USAGE = "Gõ mã cổ phiếu sau lệnh, ví dụ: <code>/gia FPT</code>"


def price_text(s: market.PriceSnapshot) -> str:
    """Nội dung tin nhắn (HTML) cho một mã — dưới 1024 ký tự để làm chú thích ảnh."""
    head = f"📈 <b>{s.ticker}</b>" + (f" · {html.escape(s.sector)}" if s.sector else "")
    lines = [
        head,
        f"Phiên {f.day(s.date)}",
        "",
        f"Giá đóng cửa: <b>{f.price(s.close)} đ</b>",
    ]
    if s.prev_close is not None:
        lines.append(f"{f.arrow(s.change)} {f.signed(s.change)} đ ({f.pct(s.change_pct)}) so với phiên trước")
    lines += [
        f"Mở cửa {f.price(s.open)} · Cao {f.price(s.high)} · Thấp {f.price(s.low)}",
        "",
        f"Khối lượng: {f.volume(s.volume)}",
    ]
    if s.volume_ratio is not None:
        lines.append(f"  = {f.number(s.volume_ratio, 1)} lần trung bình 20 phiên ({f.volume(s.avg_volume_20)})")
    lines.append(f"Giá trị ước tính: ≈ {f.money(s.value)}")
    span = "52 tuần" if s.sessions >= market.WEEKS_52 else f"{s.sessions} phiên đã niêm yết"
    lines.append(f"Vùng giá {span}: {f.price(s.low_52w)} – {f.price(s.high_52w)}")
    if s.high_52w > s.low_52w:
        where = (s.close - s.low_52w) / (s.high_52w - s.low_52w) * 100
        lines.append(f"  (đang ở mức {f.number(where)}% của vùng, 0% = thấp nhất)")
    lines += [
        "",
        "Giá cuối ngày, đã điều chỉnh theo cổ tức/chia tách.",
        wording.DISCLAIMER,
    ]
    return "\n".join(lines)


def not_found_text(text: str, r: market.Resolved) -> str:
    t = html.escape(text.strip().upper())
    if r.known:
        msg = f"Mã <b>{t}</b> chưa có dữ liệu giá (có thể đã huỷ niêm yết hoặc tạm ngừng giao dịch)."
    else:
        msg = f"Không tìm thấy mã <b>{t}</b>."
    if r.suggestions:
        msg += "\nCó phải bạn muốn: " + ", ".join(f"/gia {s}" for s in r.suggestions) + " ?"
    return msg


async def gia(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not context.args:
        await msg.reply_text(USAGE, parse_mode=ParseMode.HTML)
        return

    text = context.args[0]
    r = market.resolve(text)
    if r.ticker is None:
        await msg.reply_text(not_found_text(text, r), parse_mode=ParseMode.HTML)
        return

    await msg.chat.send_action(ChatAction.UPLOAD_PHOTO)
    df = market.load_prices(r.ticker)
    snap = market.snapshot(r.ticker, df)
    caption = price_text(snap)
    # Vẽ biểu đồ tốn CPU → chạy ở luồng khác để bot vẫn trả lời người khác.
    png = await asyncio.to_thread(charts.candles, df, f"{r.ticker} — 3 tháng gần nhất")
    await msg.reply_photo(png, caption=caption, parse_mode=ParseMode.HTML)
    log.info("gia user=%s ticker=%s", update.effective_user.id if update.effective_user else "?", r.ticker)
