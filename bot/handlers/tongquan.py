"""/tongquan <mã> — thẻ tổng quan cho người mới (ARCHITECTURE §8.2): một dòng tóm tắt, rồi từng phần ngắn."""

from __future__ import annotations

import asyncio
import html
import logging

from telegram import LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from bot import formatting as f
from bot import wording
from bot.handlers.gia import not_found_text
from bot.handlers.giaithich import explain_button
from bot.services import market
from bot.services import overview as OV
from pipelines import credibility as C

log = logging.getLogger(__name__)

USAGE = "Gõ mã cổ phiếu sau lệnh, ví dụ: <code>/tongquan FPT</code>"
NEWS_TYPE = {
    "earnings": "KQKD",
    "guidance": "kế hoạch kinh doanh",
    "dividend_cash": "cổ tức tiền",
    "dividend_stock": "cổ tức cổ phiếu",
    "issuance": "phát hành",
    "insider_trade": "giao dịch nội bộ",
    "contract": "hợp đồng / giao dịch liên quan",
    "mna": "M&A",
    "agm": "ĐHĐCĐ",
    "trading_status": "diện cảnh báo/kiểm soát",
    "penalty": "xử phạt",
    "legal": "pháp lý",
    "audit_qualified": "ý kiến kiểm toán",
    "buyback": "cổ phiếu quỹ",
    "personnel": "nhân sự",
    "listing": "niêm yết",
}


def _money(x: float) -> str:
    """10_000_000 → "10 triệu"; 8_436_000 → "8,4 triệu"."""
    m = round(x / 1e6, 1)
    return (f"{m:.0f}" if m == int(m) else f"{m:.1f}".replace(".", ",")) + " triệu"


def _summary(o: OV.Overview) -> str:
    t = f"{o.trend.icon} XU HƯỚNG {o.trend.label}" if o.trend.label else "⚪ XU HƯỚNG: chưa đủ dữ liệu"
    r = f"{o.risk_light.icon} RỦI RO {o.risk_light.label}" if o.risk_light.label else "⚪ RỦI RO: chưa đủ dữ liệu"
    return f"🚦 <b>{t} · {r}</b>"


def _trend_line(o: OV.Overview) -> str:
    parts = list(o.trend.reasons[:3])
    if o.rank_3m is not None and not any("mạnh hơn" in p for p in parts):
        parts.append(f"mạnh hơn {o.rank_3m:.0f}% số mã (3 tháng)")
    return "📈 <b>Xu hướng</b>  " + (" · ".join(parts) if parts else "chưa đủ dữ liệu")


def _market_line(o: OV.Overview) -> str | None:
    m = o.market
    if m is None:
        return None
    text = f"🌐 <b>Thị trường</b>  VN-Index: {m.regime.lower()}"
    if m.breadth is not None:
        text += f" ({m.breadth:.0f}% số mã trên MA50)"
    if m.sector and m.sector_rank:
        strength = (
            "mạnh" if m.sector_rank <= m.sectors / 3 else "yếu" if m.sector_rank > 2 * m.sectors / 3 else "trung bình"
        )
        text += f"\n      Ngành {html.escape(m.sector)}: {strength} (hạng {m.sector_rank}/{m.sectors} theo 3 tháng)"
    return text


def _vs_sector(x: float, med: float | None) -> str:
    """ " (ngành 15)" / " (cao hơn ngành: 15)" — so với trung vị ngành."""
    if not med:
        return ""
    r = x / med
    word = "cao hơn nhiều so với" if r >= 1.5 else "thấp hơn nhiều so với" if r <= 0.67 else "gần"
    return f" ({word} TB ngành {f.number(med, 1)})"


def _valuation_line(o: OV.Overview) -> str | None:
    fs = o.financial
    if fs is None:
        return None
    parts = []
    if fs.profit_ttm is not None and fs.profit_ttm < 0:
        parts.append("đang lỗ 4 quý gần nhất")
    elif fs.pe:
        parts.append(f"P/E {f.number(fs.pe, 1)}" + _vs_sector(fs.pe, o.market.sector_pe if o.market else None))
    if fs.pb:
        parts.append(f"P/B {f.number(fs.pb, 1)}" + _vs_sector(fs.pb, o.market.sector_pb if o.market else None))
    if fs.profit_ttm_yoy is not None:
        parts.append(f"LN 4 quý {f.pct(fs.profit_ttm_yoy, 0)} so với cùng kỳ")
    if not parts:
        return None
    return f"💰 <b>Định giá</b>  {' · '.join(parts)} <i>(BCTC {fs.label})</i>"


def _news_line(o: OV.Overview) -> str:
    n = o.news
    if n is None:
        return f"📰 <b>Tin gần đây</b>  không có tin quan trọng trong {OV.NEWS_DAYS} ngày"
    kind = NEWS_TYPE.get(n.news_type, "tin")
    title = html.escape(n.title if len(n.title) <= 90 else n.title[:87] + "…")
    title = f'<a href="{html.escape(n.url, quote=True)}">{title}</a>' if n.url else title
    line = f"📰 <b>Tin gần đây</b>  {C.BADGE[n.tier]} {n.published_at:%d/%m} · {kind}: {title}"
    if (imp := _impact_line(o)) is not None:
        line += "\n" + imp
    return line


def _impact_line(o: OV.Overview) -> str | None:
    """Phản ứng giá sau tin + loại tin này trước đây (chi tiết ở /tacdong)."""
    e = o.news_impact
    if e is None or (e.reaction is None and e.history is None):
        return None
    from bot.handlers.tacdong import pct

    parts = []
    if e.reaction is not None:
        parts.append(f"giá sau tin {pct(e.reaction.car)} sau {e.reaction.sessions} phiên (đã trừ thị trường)")
    if e.history is not None:
        h = f"loại tin này trước đây TB {pct(e.history.mean)}"
        if o.impact_baseline is not None:
            h += f" (tin thường {pct(o.impact_baseline)})"
        parts.append(h)
    return f"   ↳ {'; '.join(parts)} · /tacdong {o.ticker}"


def _risk_lines(o: OV.Overview) -> list[str]:
    r = o.risk
    if r is None or r.vol20 is None:
        return ["⚠️ <b>Rủi ro</b>  chưa đủ dữ liệu"]
    parts = [f"Dao động TB ±{f.number(r.vol20, 1)}%/ngày"]
    if r.worst_month_1y is not None:
        parts.append(f"tháng xấu nhất 1 năm qua {f.pct(r.worst_month_1y, 0)}")
    lines = ["⚠️ <b>Rủi ro</b>  " + " · ".join(parts)]
    left = r.loss_in_bad_month(OV.DEFAULT_AMOUNT)
    if left is not None:
        lines.append(
            f"      → {_money(OV.DEFAULT_AMOUNT)} đồng, trong 1 tháng xấu (1/20 tháng) có thể còn ~{_money(left)}"
        )
    extra = [x for x in o.risk_light.reasons if not x.startswith("dao động")]
    if extra:
        lines.append("      " + "; ".join(extra[:2]))
    return lines


def overview_text(o: OV.Overview) -> str:
    p = o.price
    change = ""
    if p.prev_close:
        change = f" ({f.pct((p.close / p.prev_close - 1) * 100)})"
    lines = [
        f"📊 <b>{o.ticker}</b> — Tổng quan phiên {p.date:%d/%m/%Y}   Giá: <b>{f.price(p.close)}</b>{change}",
        "",
        _summary(o),
        "",
        _trend_line(o),
    ]
    if (m := _market_line(o)) is not None:
        lines.append(m)
    lines.append("🔮 <b>Dự báo</b>  đang phát triển — sẽ có khi mô hình qua kiểm chứng")
    if (v := _valuation_line(o)) is not None:
        lines.append(v)
    lines.append(_news_line(o))
    lines += _risk_lines(o)
    if o.tips:
        lines += ["", "🎓 <b>Người mới nên biết</b>"] + [f"• {html.escape(t)}" for t in o.tips]
    lines += ["", "Đèn tóm tắt trạng thái hiện tại, không phải tín hiệu mua/bán.", wording.DISCLAIMER]
    return "\n".join(lines)


async def tongquan(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not context.args:
        await msg.reply_text(USAGE, parse_mode=ParseMode.HTML)
        return
    text = context.args[0]
    r = market.resolve(text)
    if r.ticker is None:
        await msg.reply_text(not_found_text(text, r).replace("/gia ", "/tongquan "), parse_mode=ParseMode.HTML)
        return
    o = await asyncio.to_thread(OV.build, r.ticker)  # đọc nhiều file — không chặn vòng lặp của bot
    if o is None:
        await msg.reply_text(f"Chưa có dữ liệu giá của <b>{r.ticker}</b>.", parse_mode=ParseMode.HTML)
        return
    await msg.reply_text(
        overview_text(o),
        parse_mode=ParseMode.HTML,
        reply_markup=explain_button(o.terms),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    log.info("tongquan user=%s ticker=%s", update.effective_user.id if update.effective_user else "?", r.ticker)
