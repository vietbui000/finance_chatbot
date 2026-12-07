"""/kythuat <mã> — chỉ báo kỹ thuật cuối ngày, diễn giải bằng lời cho người mới."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from bot import formatting as f
from bot import wording
from bot.handlers.gia import not_found_text
from bot.handlers.giaithich import explain_button
from bot.services import market
from bot.services import technical as tech

log = logging.getLogger(__name__)

USAGE = "Gõ mã cổ phiếu sau lệnh, ví dụ: <code>/kythuat FPT</code>"
TREND_ICON = {"TÍCH CỰC": "🟢", "TRUNG TÍNH": "🟡", "TIÊU CỰC": "🔴"}


def _trend_sentence(s: tech.TechnicalSnapshot) -> str:
    above = [m.n for m in s.mas if m.gap_pct > 0]
    names = {20: "ngắn hạn", 50: "trung hạn", 200: "dài hạn"}
    if len(above) == len(s.mas):
        return "Giá nằm trên mọi đường trung bình: xu hướng tăng ở " + ", ".join(names[n] for n in above) + "."
    if not above:
        return "Giá nằm dưới mọi đường trung bình: xu hướng giảm ở " + ", ".join(names[m.n] for m in s.mas) + "."
    below = [m.n for m in s.mas if m.gap_pct <= 0]
    up = " và ".join(names[n] for n in above)
    down = " và ".join(names[n] for n in below)
    if max(above) < min(below):  # trên đường ngắn, dưới đường dài
        how = f"{up} đang hồi phục, nhưng xu hướng {down} vẫn giảm"
    else:
        how = f"xu hướng {up} vẫn tăng, nhưng {down} đang yếu đi"
    return f"Giá trên MA{', MA'.join(map(str, above))} nhưng dưới MA{', MA'.join(map(str, below))}: {how}."


def _rsi_sentence(v: float) -> str:
    if v >= 70:
        return "vùng quá mua — giá đã tăng nhanh liên tục trong ngắn hạn, thường biến động mạnh hơn ở vùng này"
    if v <= 30:
        return "vùng quá bán — giá đã giảm nhanh liên tục trong ngắn hạn, thường biến động mạnh hơn ở vùng này"
    if v >= 50:
        return "trung tính, phe tăng đang chiếm ưu thế nhẹ"
    return "trung tính, phe giảm đang chiếm ưu thế nhẹ"


def _macd_sentence(s: tech.TechnicalSnapshot) -> str:
    up = s.macd > s.macd_signal
    text = "MACD trên đường tín hiệu: đà tăng" if up else "MACD dưới đường tín hiệu: đà giảm"
    if s.macd_strengthening is not None:
        text += " đang mạnh lên" if s.macd_strengthening else " đang yếu đi"
    if s.macd_cross:
        text += f" (vừa cắt {'lên' if s.macd_cross > 0 else 'xuống'} trong {tech.CROSS_LOOKBACK} phiên gần đây)"
    return text + "."


def _bollinger_sentence(s: tech.TechnicalSnapshot) -> str:
    b = s.bb_pct_b
    if b > 1:
        text = "Giá vượt lên trên dải trên — tăng mạnh bất thường so với 20 phiên qua."
    elif b < 0:
        text = "Giá rơi xuống dưới dải dưới — giảm mạnh bất thường so với 20 phiên qua."
    elif b >= 0.8:
        text = "Giá sát dải trên — đang ở vùng cao của biên độ 20 phiên."
    elif b <= 0.2:
        text = "Giá sát dải dưới — đang ở vùng thấp của biên độ 20 phiên."
    else:
        text = "Giá ở khoảng giữa dải — biến động bình thường."
    if s.bb_squeeze:
        text += (
            " Dải đang hẹp nhất khoảng 6 tháng: giá đi ngang tích luỹ, "
            "giai đoạn này thường đi trước một đợt biến động mạnh (không biết trước hướng)."
        )
    return text


def kythuat_terms(s: tech.TechnicalSnapshot) -> list[str]:
    """Thuật ngữ xuất hiện trong tin nhắn — cho nút “Giải thích”."""
    keys = ["ma"] if s.mas else []
    if s.ma_cross:
        keys.append("giaocat")
    if s.rsi is not None:
        keys += ["rsi", "quamua"] if s.rsi >= 70 or s.rsi <= 30 else ["rsi"]
    if s.macd is not None:
        keys.append("macd")
    if s.bb_pct_b is not None:
        keys.append("bollinger")
    if s.atr is not None:
        keys.append("atr")
    if s.avg_value_20 is not None:
        keys.append("thanhkhoan")
    return keys


def kythuat_text(s: tech.TechnicalSnapshot) -> str:
    """Nội dung tin nhắn (HTML), dưới giới hạn 4096 ký tự của Telegram."""
    summary = []
    if s.trend:
        summary.append(f"Xu hướng {TREND_ICON[s.trend]} <b>{s.trend}</b>")
    if s.volatility:
        summary.append(f"Dao động <b>{s.volatility}</b>")
    if s.liquidity:
        summary.append(f"Thanh khoản <b>{s.liquidity}</b>")
    lines = [
        f"📐 <b>{s.ticker}</b> · Phân tích kỹ thuật · phiên {f.day(s.date)}",
        f"Giá đóng cửa: <b>{f.price(s.close)} đ</b>",
        "",
        "🚦 " + " · ".join(summary),
    ]

    if s.mas:
        lines += ["", "<b>📈 Đường trung bình (MA)</b>"]
        for m in s.mas:
            where = "giá đang trên" if m.gap_pct > 0 else "giá đang dưới"
            lines.append(f"• MA{m.n}: {f.price(m.value)} đ — {where} ({f.pct(m.gap_pct, 1)})")
        lines.append(_trend_sentence(s))
        if s.ma_cross:
            name = "giao cắt vàng" if s.ma_cross > 0 else "giao cắt tử thần"
            way = "lên trên" if s.ma_cross > 0 else "xuống dưới"
            lines.append(f"MA50 vừa cắt {way} MA200 trong {tech.MA_CROSS_LOOKBACK} phiên qua (thường gọi là “{name}”).")

    if s.changes:
        lines += ["", "<b>📊 Thay đổi giá</b>", " · ".join(f"{k} {f.pct(v, 1)}" for k, v in s.changes.items())]

    momentum = []
    if s.rsi is not None:
        momentum.append(f"• RSI 14 phiên: <b>{f.number(s.rsi)}</b> — {_rsi_sentence(s.rsi)}.")
    if s.macd is not None and s.macd_signal is not None:
        momentum.append(f"• {_macd_sentence(s)}")
    if momentum:
        lines += ["", "<b>⚡ Động lượng</b>", *momentum]

    if s.bb_pct_b is not None:
        lines += ["", "<b>📏 Dải Bollinger</b>", _bollinger_sentence(s)]

    if s.atr is not None and s.atr_pct is not None:
        per_10m = 10e6 * s.atr_pct / 100
        lines += [
            "",
            "<b>🎢 Mức dao động (ATR 14 phiên)</b>",
            f"Trung bình {f.number(s.atr_pct, 1)}% mỗi phiên (≈ {f.price(s.atr)} đ).",
            f"Ví dụ: 10 triệu đồng cổ phiếu này thường lên xuống khoảng ±{f.money(per_10m)} mỗi phiên.",
        ]

    if s.avg_value_20 is not None:
        lines += ["", "<b>💧 Thanh khoản</b>", f"Giá trị giao dịch TB 20 phiên: ≈ {f.money(s.avg_value_20)}/phiên."]
        if s.volume_ratio == 0:
            lines.append("Phiên gần nhất không có giao dịch nào (giá đóng cửa là giá tham chiếu).")
        elif s.volume_ratio is not None:
            lines.append(f"Khối lượng phiên gần nhất bằng {f.number(s.volume_ratio, 1)} lần trung bình 20 phiên.")
        if s.avg_value_20 < tech.LOW_LIQUIDITY:
            lines.append("⚠️ Thanh khoản thấp: khó giao dịch số lượng lớn mà không làm giá biến động.")

    if s.sessions < 200:
        lines += ["", f"<i>Mã mới có {s.sessions} phiên giao dịch nên một số chỉ báo dài hạn chưa tính được.</i>"]

    lines += [
        "",
        "Chỉ báo kỹ thuật mô tả diễn biến giá đã qua, không cho biết chắc chắn giá sắp tới.",
        "Gõ <code>/giaithich RSI</code> (hoặc MACD, MA, Bollinger, ATR…) để hiểu thêm.",
        wording.DISCLAIMER,
    ]
    return "\n".join(lines)


async def kythuat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not context.args:
        await msg.reply_text(USAGE, parse_mode=ParseMode.HTML)
        return
    text = context.args[0]
    r = market.resolve(text)
    if r.ticker is None:
        await msg.reply_text(not_found_text(text, r).replace("/gia ", "/kythuat "), parse_mode=ParseMode.HTML)
        return
    snap = tech.snapshot(r.ticker, market.load_prices(r.ticker))
    if snap is None:
        await msg.reply_text(
            f"Mã <b>{r.ticker}</b> mới có ít hơn {tech.MIN_SESSIONS} phiên giao dịch, "
            "chưa đủ dữ liệu để tính chỉ báo kỹ thuật.",
            parse_mode=ParseMode.HTML,
        )
        return
    await msg.reply_text(
        kythuat_text(snap), parse_mode=ParseMode.HTML, reply_markup=explain_button(kythuat_terms(snap))
    )
    log.info("kythuat user=%s ticker=%s", update.effective_user.id if update.effective_user else "?", r.ticker)
