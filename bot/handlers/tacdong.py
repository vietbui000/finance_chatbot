"""/tacdong <mã> — giá đã phản ứng thế nào với các tin gần đây, và loại tin đó trước đây thường kéo theo gì
(ARCHITECTURE §9.7)."""

from __future__ import annotations

import asyncio
import html
import logging

import pandas as pd
from telegram import LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from bot import wording
from bot.handlers.gia import not_found_text
from bot.handlers.giaithich import explain_button
from bot.handlers.tongquan import NEWS_TYPE
from bot.services import impact as IM
from bot.services import market
from core import calendar

log = logging.getLogger(__name__)

USAGE = "Gõ mã cổ phiếu sau lệnh, ví dụ: <code>/tacdong FPT</code>"
N_EVENTS = 8
TITLE_MAX = 80

KIND_LABEL = {
    "earnings": "KQKD",
    "cash_dividend": "cổ tức tiền",
    "stock_dividend": "cổ tức cổ phiếu",
    "bonus": "cổ phiếu thưởng",
    "rights": "phát hành quyền mua",
    "esop": "ESOP",
    "insider_trade": "giao dịch nội bộ",
}
VERSUS = {1: "cao hơn tin thường", -1: "thấp hơn tin thường", 0: "chưa khác rõ tin thường"}


def pct(x: float, nd: int = 1) -> str:
    """0,0241 → "+2,4%"; dấu trừ thật (−)."""
    v = round(x * 100, nd)
    s = f"{abs(v):.{nd}f}".replace(".", ",")
    return ("+" if v > 0 else "−" if v < 0 else "") + s + "%"


def label(e: IM.EventImpact) -> str:
    return KIND_LABEL.get(e.kind) if e.structured else NEWS_TYPE.get(e.kind, "tin")


def reaction_text(e: IM.EventImpact, today) -> str:
    r = e.reaction
    if r is None:
        recent = (pd.Timestamp(today) - e.published_at.normalize()).days <= 3
        return "chưa có phiên giao dịch sau tin" if recent else "chưa đủ dữ liệu giá để đo"
    s = f"giá sau tin <b>{pct(r.car)}</b> sau {r.sessions} phiên"
    if r.abn_value is not None and r.abn_value >= 1.5:
        s += f" · GTGD gấp {r.abn_value:.1f} lần TB".replace(".", ",")
    if r.shared:
        s += " · <i>cùng phiên với tin khác, không tách riêng được</i>"
    return s


def history_text(e: IM.EventImpact, baseline: float | None) -> str | None:
    h = e.history
    if h is None:
        return None
    what = f"{label(e)} cùng mức" if h.same_size else f"tin {label(e)}"
    n = f"{h.n:,}".replace(",", ".")
    s = f"📚 {n} lần {what} trước đây: TB {pct(h.mean)} sau {IM.WINDOW_SESSIONS} phiên, {h.pos:.0%} tăng"
    v = h.versus(baseline)
    return s + (f" → {VERSUS[v]}" if v is not None else "")


def event_text(e: IM.EventImpact, baseline: float | None, today) -> str:
    title = e.title if len(e.title) <= TITLE_MAX else e.title[: TITLE_MAX - 1] + "…"
    lines = [f"<b>{e.published_at:%d/%m}</b> · {html.escape(label(e))} — {html.escape(title)}"]
    if e.detail:
        lines.append(f"   {html.escape(e.detail)}")
    lines.append(f"   {reaction_text(e, today)}")
    if (h := history_text(e, baseline)) is not None:
        lines.append(f"   {h}")
    return "\n".join(lines)


def impact_text(t: IM.TickerImpact, today=None, n: int = N_EVENTS) -> str:
    today = today or calendar.now().date()
    head = [
        f"📊 <b>{t.ticker} — tác động của tin gần đây</b> ({IM.DAYS} ngày)",
        "<i>Tác động = giá thay đổi bao nhiêu sau tin, đã trừ phần đi theo thị trường chung (VN-Index).</i>",
        "",
    ]
    if not t.events:
        body = [f"Không có tin quan trọng hay sự kiện nào của {t.ticker} trong {IM.DAYS} ngày qua."]
    else:
        body = [event_text(e, t.baseline, today) + "\n" for e in t.events[:n]]
    foot = []
    if not t.has_stats:
        foot.append("Chưa có thống kê lịch sử — bot đang dựng lại dữ liệu.")
    elif t.baseline is not None:
        foot.append(
            f"<i>Mốc so sánh: tin thường (thông báo hành chính) TB {pct(t.baseline)} sau {IM.WINDOW_SESSIONS} phiên "
            "— cổ phiếu vừa và nhỏ hay kém VN-Index, nên so với mức này thay vì 0. Lịch sử từ 2015, mã có GTGD "
            "≥ 1 tỷ/phiên.</i>"
        )
    if t.has_stats and t.low_liquidity:
        foot.append(
            f"⚠️ {t.ticker} thanh khoản thấp (&lt; 1 tỷ/phiên): giá phản ứng thất thường; số lịch sử lấy từ "
            "các mã giao dịch nhiều hơn."
        )
    foot += [
        "Trung bình không nói trước được lần này: cùng một loại tin, giá từng lần có thể đi ngược nhau.",
        wording.DISCLAIMER,
    ]
    text = "\n".join(head + body + foot)
    return text if len(text) <= 4096 or n <= 1 else impact_text(t, today, n - 1)


async def tacdong(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not context.args:
        await msg.reply_text(USAGE, parse_mode=ParseMode.HTML)
        return
    text = context.args[0]
    r = market.resolve(text)
    if r.ticker is None:
        await msg.reply_text(not_found_text(text, r).replace("/gia ", "/tacdong "), parse_mode=ParseMode.HTML)
        return
    t = await asyncio.to_thread(IM.ticker_impact, r.ticker)
    if t is None:
        no_data = f"Chưa đủ dữ liệu giá để đo tác động của tin cho <b>{r.ticker}</b>."
        await msg.reply_text(no_data, parse_mode=ParseMode.HTML)
        return
    await msg.reply_text(
        impact_text(t),
        parse_mode=ParseMode.HTML,
        link_preview_options=LinkPreviewOptions(is_disabled=True),
        reply_markup=explain_button(["tacdong"]),
    )
    log.info("tacdong user=%s ticker=%s", update.effective_user.id if update.effective_user else "?", r.ticker)
