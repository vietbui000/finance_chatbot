"""/xephang [ngành] — xếp hạng thử nghiệm (bản 0, ARCHITECTURE §9.5): top 10 theo điểm tổng hợp, kèm rủi ro."""

from __future__ import annotations

import asyncio
import html
import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from bot import formatting as f
from bot import wording
from bot.handlers.giaithich import explain_button
from bot.services import ranking as RK
from ml.ranking import MIN_VALUE

log = logging.getLogger(__name__)


def _pct(x: float, nd: int = 1) -> str:
    return f.number(x, nd).replace("-", "−")


def _line(i: int, x: RK.RankLine, in_sector: bool) -> str:
    head = f"{i}. <b>{x.ticker}</b> · {f.number(x.score)} điểm"
    head += f" (hạng {x.rank} toàn bảng)" if in_sector and x.rank != i else ""
    if not in_sector and x.sector:
        head += f" · {html.escape(x.sector)}"
    risk = []
    if x.vol_pct is not None:
        risk.append(f"dao động {_pct(x.vol_pct)}%/phiên")
    if x.from_high_pct is not None:
        risk.append("ở đỉnh 52 tuần" if x.from_high_pct > -0.5 else f"cách đỉnh 52 tuần {_pct(x.from_high_pct, 0)}%")
    if x.flagged:
        more = f" (+{len(x.flagged) - 1})" if len(x.flagged) > 1 else ""
        risk.append(f"⚠️ {html.escape(x.flagged[0])}{more}")
    return head + ("\n   " + " · ".join(risk) if risk else "")


def evidence_text(e: RK.Evidence = RK.EVIDENCE) -> str:
    return (
        f"📊 <b>Kiểm chứng {e.period}</b> (dữ liệu quá khứ, đã trừ phí): 10 mã điểm cao nhất, giữ 1 tháng rồi đổi "
        f"theo bảng mới → <b>{f.pct(e.top_annual, 1)}/năm</b>; VN-Index {f.pct(e.vnindex_annual, 1)}/năm, "
        f"chia đều mọi mã {f.pct(e.equal_annual, 1)}/năm. Hơn VN-Index {e.years_beat_vnindex} năm. "
        f"Năm tệ nhất {e.worst_year}: {_pct(e.worst_year_return, 0)}%; có lúc sụt {_pct(e.max_drawdown, 0)}% "
        f"từ đỉnh. Đổi danh sách mỗi tuần chỉ còn {f.pct(e.weekly_annual, 1)}/năm vì phí giao dịch.\n"
        f"🔒 Thử trên {e.holdout_period} (dữ liệu để riêng, không dùng khi xây công thức): top 10 "
        f"{f.pct(e.holdout_top, 1)}, chia đều {f.pct(e.holdout_equal, 1)}, VN-Index {f.pct(e.holdout_vnindex, 1)} — "
        "giai đoạn thị trường giảm, quá ngắn để kết luận."
    )


def ranking_text(r: RK.Ranking) -> str:
    title = "🧪 <b>Xếp hạng thử nghiệm</b>"
    if r.sector:
        title += f" — {html.escape(r.sector)}"
    lines = [
        f"{title} · phiên {r.date:%d/%m/%Y}",
        f"<i>Điểm 0–100 từ 2 yếu tố đã kiểm chứng: dao động thấp và giá gần đỉnh 52 tuần. "
        f"Chỉ xét {r.universe} mã có GTGD ≥ {MIN_VALUE / 1e9:g} tỷ/phiên.</i>",
        "",
    ]
    if not r.lines:
        lines.append("Ngành này chưa có mã nào đủ thanh khoản để xếp hạng.")
    lines += [_line(i, x, r.sector is not None) for i, x in enumerate(r.lines, 1)]
    lines += [
        "",
        evidence_text(),
        "",
        "⚠️ Điểm cao = giống nhóm mã trong quá khứ có lợi suất tốt hơn, <b>không</b> phải dự báo cho từng mã. "
        "Bảng chưa xét BCTC, tin tức hay định giá — xem /kiemtra &lt;mã&gt; trước khi quan tâm tới một mã.",
    ]
    if not r.sector:
        lines.append("Lọc theo ngành: <code>/xephang ngân hàng</code>")
    lines.append(wording.DISCLAIMER)
    return "\n".join(lines)


def candidates_text(query: str, r: RK.Ranking) -> str:
    q = html.escape(query)
    head = f"Có nhiều ngành khớp “{q}”:" if r.matched else f"Không thấy ngành “{q}”. Các ngành có xếp hạng:"
    return "\n".join([head, *(f"• <code>/xephang {html.escape(s)}</code>" for s in r.candidates)])


async def xephang(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    query = " ".join(context.args or []).strip() or None
    r = await asyncio.to_thread(RK.build, query)
    if r is None:
        await msg.reply_text("Chưa có bảng xếp hạng — bot đang cập nhật dữ liệu, bạn thử lại sau nhé.")
        return
    if r.candidates:
        await msg.reply_text(candidates_text(query or "", r), parse_mode=ParseMode.HTML)
        return
    await msg.reply_text(
        ranking_text(r), parse_mode=ParseMode.HTML, reply_markup=explain_button(["xephang", "dauhieu", "sutgiam"])
    )
    log.info("xephang user=%s sector=%s", update.effective_user.id if update.effective_user else "?", r.sector)
