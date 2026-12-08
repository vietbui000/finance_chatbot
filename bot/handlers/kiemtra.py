"""/kiemtra <mã> [% vốn chấp nhận mất] [% cắt lỗ] — danh sách kiểm tra rủi ro (ARCHITECTURE §8.4)."""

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
from bot.services import checklist as CL
from bot.services import market

log = logging.getLogger(__name__)

USAGE = (
    "Gõ mã cổ phiếu sau lệnh, ví dụ: <code>/kiemtra FPT</code>\n"
    "Thêm 2 con số để tính cỡ vị thế theo ý bạn: <code>/kiemtra FPT 2 7</code> "
    "(chấp nhận mất tối đa 2% tổng vốn, cắt lỗ ở −7%)."
)


def _num(s: str) -> float:
    return float(s.replace(",", ".").rstrip("%"))


def parse_args(args: list[str]) -> tuple[str, float, float]:
    """(mã, % vốn chấp nhận mất, % cắt lỗ). ValueError nếu số không hợp lệ."""
    risk_pct, stop_pct = CL.DEFAULT_RISK, CL.DEFAULT_STOP
    if len(args) >= 2:
        risk_pct = _num(args[1])
    if len(args) >= 3:
        stop_pct = abs(_num(args[2]))
    if not (0 < risk_pct <= 20 and 0 < stop_pct <= 50):
        raise ValueError
    return args[0], risk_pct, stop_pct


def checklist_text(cl: CL.Checklist) -> str:
    o = cl.overview
    p = o.price
    lines = [
        f"🔍 <b>{o.ticker}</b> — Kiểm tra rủi ro (phiên {p.date:%d/%m/%Y})   Giá: <b>{f.price(p.close)}</b>",
        "",
        f"✅ {cl.count(CL.OK)} · ⚠️ {cl.count(CL.WARN)} · ❌ {cl.count(CL.BAD)}",
        "",
    ]
    lines += [f"{i.icon} <b>{i.title}</b>: {html.escape(i.detail)}" for i in cl.items]
    s = cl.sizing
    if s is not None:
        w = f.number(s.max_weight, 1)
        lines += [
            "",
            "📐 <b>Cỡ vị thế — công thức</b>",
            f"Nếu chỉ chấp nhận mất tối đa <b>{f.number(s.risk_pct, 1)}%</b> tổng vốn và cắt lỗ ở "
            f"<b>−{f.number(s.stop_pct, 1)}%</b>, thì khoản đặt vào một mã tối đa "
            f"= {f.number(s.risk_pct, 1)}% ÷ {f.number(s.stop_pct, 1)}% ≈ <b>{w}%</b> tổng vốn.",
        ]
        if s.stop_in_days is not None and s.stop_in_days < 2.5:
            lines.append(
                f"⚠️ Mức −{f.number(s.stop_pct, 1)}% chỉ bằng ~{f.number(s.stop_in_days, 1)} lần dao động một phiên "
                f"của {o.ticker}: dao động thường ngày cũng có thể chạm mức này."
            )
        lines.append(f"<i>Đổi con số: /kiemtra {o.ticker} &lt;% vốn&gt; &lt;% cắt lỗ&gt;</i>")
    lines += ["", f"Xem thêm: /tongquan {o.ticker} · /tin {o.ticker}", wording.DISCLAIMER]
    return "\n".join(lines)


async def kiemtra(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not context.args:
        await msg.reply_text(USAGE, parse_mode=ParseMode.HTML)
        return
    try:
        text, risk_pct, stop_pct = parse_args(context.args)
    except ValueError:
        await msg.reply_text(
            "Con số chưa hợp lệ. % vốn chấp nhận mất trong (0, 20], % cắt lỗ trong (0, 50].\n" + USAGE,
            parse_mode=ParseMode.HTML,
        )
        return
    r = market.resolve(text)
    if r.ticker is None:
        await msg.reply_text(not_found_text(text, r).replace("/gia ", "/kiemtra "), parse_mode=ParseMode.HTML)
        return
    cl = await asyncio.to_thread(CL.build, r.ticker, risk_pct=risk_pct, stop_pct=stop_pct)
    if cl is None:
        await msg.reply_text(f"Chưa có dữ liệu giá của <b>{r.ticker}</b>.", parse_mode=ParseMode.HTML)
        return
    await msg.reply_text(
        checklist_text(cl),
        parse_mode=ParseMode.HTML,
        reply_markup=explain_button(["thanhkhoan", "var", "sutgiam", "pe", "vithe"]),
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )
    log.info("kiemtra user=%s ticker=%s", update.effective_user.id if update.effective_user else "?", r.ticker)
