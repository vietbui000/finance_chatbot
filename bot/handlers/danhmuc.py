"""/danhmuc — danh mục **tự nhập** (mã + khối lượng) và phân tích rủi ro (ARCHITECTURE §8.4, §10.2).

/danhmuc                        xem phân tích
/danhmuc FPT 1000 VCB 500       ghi khối lượng (ghi đè; 0 = bỏ mã)
/danhmuc xoa FPT                bỏ mã; /danhmuc xoa — bỏ cả danh mục
"""

from __future__ import annotations

import asyncio
import html
import logging
import re

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from bot import formatting as f
from bot import wording
from bot.handlers.giaithich import explain_button
from bot.services import market
from bot.services import portfolio as PF
from bot.services import users as U

log = logging.getLogger(__name__)

USAGE = (
    "💼 <b>Danh mục tự nhập</b> — bot chỉ lưu mã và khối lượng bạn gõ, không kết nối tài khoản chứng khoán.\n\n"
    "• Nhập/sửa: <code>/danhmuc FPT 1000 VCB 500</code> (khối lượng cổ phiếu; 0 = bỏ mã)\n"
    "• Xem phân tích: <code>/danhmuc</code>\n"
    "• Bỏ mã: <code>/danhmuc xoa FPT</code> · bỏ cả danh mục: <code>/danhmuc xoa</code>\n"
    "• Xoá mọi dữ liệu của bạn: /xoadulieu\n\n"
    "Phân tích gồm: tỉ trọng theo mã và ngành, mức lỗ trong một tháng xấu quy ra tiền, "
    "các mã có thật sự đa dạng hoá không."
)
_QTY_RE = re.compile(r"^\d{1,3}([.,]\d{3})+$|^\d+$")


class InputError(ValueError):
    pass


def parse_quantity(s: str) -> float:
    """ "1000", "1.000", "1,000" → 1000 (số nguyên cổ phiếu)."""
    if not _QTY_RE.match(s):
        raise InputError(f"Khối lượng “{s}” chưa hợp lệ — gõ số nguyên, ví dụ 1000.")
    return float(re.sub(r"[.,]", "", s))


def parse_pairs(args: list[str]) -> dict[str, float]:
    """["FPT", "1000", "vcb", "500"] → {"FPT": 1000, "VCB": 500}. Chưa kiểm tra mã có tồn tại."""
    if len(args) % 2:
        raise InputError("Mỗi mã cần đi kèm khối lượng, ví dụ: /danhmuc FPT 1000 VCB 500")
    out: dict[str, float] = {}
    for t, q in zip(args[::2], args[1::2], strict=True):
        out[t.strip().upper()] = parse_quantity(q)
    return out


def _m(x: float) -> str:
    return f.money(x)


def report_text(r: PF.Report) -> str:
    lines = [
        f"💼 <b>Danh mục của bạn</b> — giá phiên {r.date:%d/%m/%Y}",
        f"Tổng giá trị: <b>~{_m(r.total)}</b> ({len(r.positions)} mã)",
        "",
    ]
    for p in r.positions:
        sector = f" · {html.escape(p.sector)}" if p.sector else ""
        lines.append(f"• <b>{p.ticker}</b> {f.number(p.quantity)} cp · {_m(p.value)} · <b>{p.weight:.0f}%</b>{sector}")
    if len(r.sectors) > 1:
        lines.append("🏭 Theo ngành: " + " · ".join(f"{html.escape(s)} {w:.0f}%" for s, w in r.sectors[:5]))

    lines += ["", "⚠️ <b>Rủi ro cả danh mục</b>"]
    left = r.left_after_bad_month()
    if left is not None:
        lines.append(
            f"→ {_m(r.total)}, trong 1 tháng xấu (1/20 tháng) có thể còn <b>~{_m(left)}</b> ({f.pct(r.var95_month, 0)})"
        )
        if r.var_undiversified is not None and len(r.positions) > 1:
            gain = r.var95_month - r.var_undiversified
            lines.append(
                f"   Nếu mọi mã cùng xấu một lúc: {f.pct(r.var_undiversified, 0)} — "
                + (
                    f"các mã bù trừ nhau giúp bớt ~{gain:.0f} điểm %"
                    if gain >= 1
                    else "các mã gần như không bù trừ nhau"
                )
            )
        if r.worst_month_1y is not None:
            lines.append(f"   Tháng xấu nhất 1 năm qua: {f.pct(r.worst_month_1y, 0)}")
    elif r.short_history:
        lines.append("Chưa tính được mức lỗ tháng xấu: " + ", ".join(r.short_history) + " chưa đủ 1 năm lịch sử giá.")
    if r.avg_corr is not None:
        line = f"🔗 Tương quan trung bình giữa các mã: {f.number(r.avg_corr, 2)}"
        if r.pairs:
            line += " · đi cùng nhau nhiều: " + ", ".join(f"{a}–{b} ({f.number(c, 2)})" for a, b, c in r.pairs)
        lines.append(line)

    if r.warnings:
        lines += ["", "🚩 <b>Cần để ý</b>"] + [f"• {html.escape(w)}" for w in r.warnings]
    if r.missing:
        lines += ["", "Không còn dữ liệu giá (đã huỷ niêm yết?): " + ", ".join(r.missing)]
    lines += [
        "",
        "<i>Chỉ dùng khối lượng bạn tự nhập. Sửa: /danhmuc FPT 1000 · bỏ mã: /danhmuc xoa FPT · "
        "xoá hết: /xoadulieu</i>",
        wording.DISCLAIMER,
    ]
    return "\n".join(lines)


async def _show(update: Update, uid: int, prefix: str = "") -> None:
    msg = update.effective_message
    holdings = await asyncio.to_thread(U.holdings, uid)
    if not holdings:
        await msg.reply_text(prefix + USAGE, parse_mode=ParseMode.HTML)
        return
    rep = await asyncio.to_thread(PF.analyse, holdings)
    if rep is None:
        await msg.reply_text(prefix + "Chưa có dữ liệu giá cho các mã trong danh mục.", parse_mode=ParseMode.HTML)
        return
    await msg.reply_text(
        prefix + report_text(rep),
        parse_mode=ParseMode.HTML,
        reply_markup=explain_button(["var", "tuongquan", "dadanghoa", "thanhkhoan"]),
    )


async def danhmuc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    user = update.effective_user
    if user is None:
        return
    uid = user.id
    args = context.args or []
    if not args:
        await _show(update, uid)
        return

    if args[0].lower() in ("xoa", "xóa", "xoá"):
        targets = [a.strip().upper() for a in args[1:]] or None
        n = await asyncio.to_thread(U.remove_holdings, uid, targets)
        what = "cả danh mục" if targets is None else ", ".join(targets)
        await msg.reply_text(f"🗑 Đã bỏ {what} ({n} mã).", parse_mode=ParseMode.HTML)
        log.info("danhmuc xoa user=%s n=%d", uid, n)
        return

    try:
        items = parse_pairs(args)
    except InputError as e:
        await msg.reply_text(f"{html.escape(str(e))}\n\n{USAGE}", parse_mode=ParseMode.HTML)
        return
    bad = []
    for t in items:
        r = await asyncio.to_thread(market.resolve, t)
        if r.ticker is None:
            hint = f" (có phải: {', '.join(r.suggestions)}?)" if r.suggestions else ""
            bad.append(html.escape(t) + hint)
    if bad:
        await msg.reply_text("Không tìm thấy mã: " + "; ".join(bad) + ". Chưa lưu gì.", parse_mode=ParseMode.HTML)
        return
    try:
        await asyncio.to_thread(U.set_holdings, uid, items)
    except U.TooManyHoldings:
        await msg.reply_text(f"Danh mục tối đa {U.MAX_HOLDINGS} mã. Chưa lưu gì.")
        return
    log.info("danhmuc set user=%s n=%d", uid, len(items))
    await _show(update, uid, prefix="✅ Đã lưu.\n\n")
