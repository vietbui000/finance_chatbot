"""/thitruong — trạng thái thị trường, độ rộng, ngành mạnh/yếu (ARCHITECTURE §8.1, §9.3).

/thitruong            xem ngay
/thitruong dangky     nhận bản tóm tắt sau mỗi phiên (~17:15, task send_market_summary)
/thitruong huy        thôi nhận
"""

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
from bot.services import market_summary as MS
from bot.services import users as U

log = logging.getLogger(__name__)

REGIME_ICON = {"TĂNG": "🟢", "GIẢM": "🔴", "ĐI NGANG": "🟡", "BIẾN ĐỘNG MẠNH": "🟠"}
REGIME_MEANING = {
    "TĂNG": "phần lớn cổ phiếu được hưởng lợi từ xu hướng chung",
    "GIẢM": "phần lớn cổ phiếu chịu áp lực, kể cả mã có kết quả kinh doanh tốt",
    "ĐI NGANG": "chưa có xu hướng rõ, từng mã đi theo câu chuyện riêng",
    "BIẾN ĐỘNG MẠNH": "giá lên xuống mạnh hơn bình thường, lãi/lỗ có thể đến nhanh",
}
SUB_ON = ("dangky", "đăngký", "dang_ky", "on", "bat")
SUB_OFF = ("huy", "huỷ", "hủy", "off", "tat")


def _sector(s: MS.SectorLine) -> str:
    return f"{html.escape(s.sector)} ({f.pct(s.ret_3m, 0)})"


def summary_text(s: MS.MarketSummary, footer: str = "") -> str:
    chg = f" ({f.pct(s.change_1d)})" if s.change_1d is not None else ""
    lines = [
        f"🌐 <b>Thị trường</b> — phiên {s.date:%d/%m/%Y}",
        "",
        f"{REGIME_ICON.get(s.regime, '⚪')} <b>VN-Index: {s.regime}</b> · {f.number(s.close, 2)} điểm{chg}",
        f"<i>{html.escape(REGIME_MEANING.get(s.regime, ''))}</i>",
        f"Vì sao: {html.escape(s.reason)}",
    ]
    if s.ret_1m is not None:
        lines.append(f"1 tháng qua: {f.pct(s.ret_1m, 1)}")
    if s.others:
        lines.append(
            " · ".join(
                f"{name} {f.number(v, 2)}" + (f" ({f.pct(c)})" if c is not None else "") for name, v, c in s.others
            )
        )
    lines.append("")
    if s.up is not None:
        lines.append(f"📊 Phiên này: {s.up} mã tăng · {s.down} mã giảm · {s.flat} đứng giá")
    if s.breadth is not None:
        b = f"📏 Độ rộng: <b>{s.breadth:.0f}%</b> số mã đang trên MA50"
        if s.breadth_before is not None:
            d = s.breadth - s.breadth_before
            b += f" ({'+' if d >= 0 else '−'}{abs(d):.0f} điểm so với {MS.BREADTH_LOOKBACK} phiên trước)"
        lines.append(b)
    if s.strong:
        lines += [
            "",
            "💪 <b>Ngành mạnh nhất 3 tháng</b>: " + " · ".join(_sector(x) for x in s.strong),
        ]
    if s.weak:
        lines.append("🥀 <b>Ngành yếu nhất 3 tháng</b>: " + " · ".join(_sector(x) for x in s.weak))
    if s.strong:
        lines.append("<i>(lợi suất 3 tháng trung vị của các mã trong ngành)</i>")
    if footer:
        lines += ["", footer]
    lines += ["", wording.DISCLAIMER]
    return "\n".join(lines)


SUB_HINT = "🔔 Nhận bản này sau mỗi phiên: /thitruong dangky"
UNSUB_HINT = "🔕 Thôi nhận bản tóm tắt: /thitruong huy"


async def thitruong(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    uid = update.effective_user.id if update.effective_user else None
    arg = (context.args or [""])[0].lower()
    if uid is not None and arg in SUB_ON:
        await asyncio.to_thread(U.set_setting, uid, U.MARKET_SUMMARY, True)
        await msg.reply_text(
            "🔔 Đã đăng ký. Bot sẽ gửi tóm tắt thị trường sau mỗi phiên giao dịch (khoảng 17:15).\n" + UNSUB_HINT
        )
        log.info("thitruong dangky user=%s", uid)
        return
    if uid is not None and arg in SUB_OFF:
        await asyncio.to_thread(U.set_setting, uid, U.MARKET_SUMMARY, None)
        await msg.reply_text("🔕 Đã huỷ đăng ký tóm tắt thị trường.")
        log.info("thitruong huy user=%s", uid)
        return

    s = await asyncio.to_thread(MS.build)
    if s is None:
        await msg.reply_text("Chưa có dữ liệu thị trường — bot đang cập nhật, bạn thử lại sau nhé.")
        return
    subscribed = uid is not None and bool((await asyncio.to_thread(U.get_settings, uid)).get(U.MARKET_SUMMARY))
    await msg.reply_text(
        summary_text(s, UNSUB_HINT if subscribed else SUB_HINT),
        parse_mode=ParseMode.HTML,
        reply_markup=explain_button(["dorong", "ma", "xuhuong"]),
    )
