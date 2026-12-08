"""/bctc <mã> — kết quả kinh doanh các quý gần nhất, bảng cân đối và chỉ số tài chính chính."""

from __future__ import annotations

import html
import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from bot import formatting as f
from bot import wording
from bot.handlers.gia import not_found_text
from bot.handlers.giaithich import explain_button
from bot.services import financials, market

log = logging.getLogger(__name__)

USAGE = "Gõ mã cổ phiếu sau lệnh, ví dụ: <code>/bctc FPT</code>"

REVENUE_LABEL = {
    "general": "Doanh thu thuần",
    "securities": "Doanh thu hoạt động",
    "bank": "Tổng thu nhập hoạt động",
    "insurance": "Doanh thu phí bảo hiểm thuần",
}
TYPE_LABEL = {"bank": "Ngân hàng", "securities": "Chứng khoán", "insurance": "Bảo hiểm"}

# (tên, cách đọc cho người mới) — giá trị là phần trăm, trừ debt_to_equity (lần)
RATIO_TEXT = {
    "roe": ("ROE", "100 đ vốn chủ sở hữu tạo ra {v} đ lợi nhuận mỗi năm"),
    "roa": ("ROA", "100 đ tài sản tạo ra {v} đ lợi nhuận mỗi năm"),
    "gross_margin": ("Biên lợi nhuận gộp", "100 đ doanh thu còn {v} đ sau giá vốn"),
    "net_margin": ("Biên lợi nhuận ròng", "100 đ doanh thu còn {v} đ lợi nhuận sau thuế"),
    "nim": ("NIM", "chênh lệch lãi cho vay và lãi huy động"),
    "npl": ("Tỷ lệ nợ xấu", "phần dư nợ khó thu hồi"),
    "casa": ("CASA", "tiền gửi không kỳ hạn — nguồn vốn rẻ của ngân hàng"),
    "debt_to_equity": ("Nợ / Vốn chủ", "mỗi 1 đ vốn chủ đi kèm {v} đ nợ phải trả"),
}


def _growth(x: float | None) -> str:
    return f" ({f.pct(x, 1)})" if x is not None else ""


def _money(x: float | None) -> str:
    return f.money(x) if x is not None else "—"


def bctc_text(s: financials.FinancialSnapshot) -> str:
    """Nội dung tin nhắn (HTML), dưới giới hạn 4096 ký tự của Telegram."""
    rev_label = REVENUE_LABEL.get(s.company_type, "Doanh thu thuần")
    kind = TYPE_LABEL.get(s.company_type)
    published = f.day(s.published) + (" — ước tính" if s.published_estimated else "")
    lines = [
        f"📊 <b>{s.ticker}</b> · Báo cáo tài chính" + (f" · {kind}" if kind else ""),
        f"{'Năm' if s.annual else 'Quý'} gần nhất: <b>{s.label}</b> (công bố {published})",
    ]
    if s.annual:
        lines.append("<i>Công ty chỉ công bố BCTC năm, không có BCTC quý.</i>")
    lines += [
        "",
        "<b>Kết quả từng năm</b> (% so với năm trước)"
        if s.annual
        else "<b>Kết quả từng quý</b> (% so với cùng quý năm trước)",
    ]
    for q in s.periods:
        lines.append(f"• <b>{q.label}</b>")
        lines.append(f"  {rev_label}: {_money(q.revenue)}{_growth(q.revenue_yoy)}")
        lines.append(f"  Lợi nhuận: {_money(q.profit)}{_growth(q.profit_yoy)}")

    if s.revenue_ttm is not None or s.profit_ttm is not None:
        lines += ["", "<b>Cộng 4 quý gần nhất</b>"]
        if s.revenue_ttm is not None:
            lines.append(f"{rev_label}: {_money(s.revenue_ttm)}")
        if s.profit_ttm is not None:
            yoy = f" ({f.pct(s.profit_ttm_yoy, 1)} so với 4 quý trước đó)" if s.profit_ttm_yoy is not None else ""
            lines.append(f"Lợi nhuận: {_money(s.profit_ttm)}{yoy}")

    if s.total_assets is not None:
        lines += [
            "",
            f"<b>Bảng cân đối</b> (cuối {s.label.replace('Năm', 'năm')})",
            f"Tổng tài sản: {_money(s.total_assets)}",
            f"Nợ phải trả: {_money(s.liabilities)}",
            f"Vốn chủ sở hữu: {_money(s.equity)}",
        ]

    ratio_lines = []
    for key, (name, explain) in RATIO_TEXT.items():
        v = s.ratios.get(key)
        if v is None:
            continue
        if key == "debt_to_equity":
            shown, inline = f.number(v, 2) + " lần", f.number(v, 2)
        else:
            shown, inline = f.number(v, 1) + "%", f.number(v, 1)
        ratio_lines.append(f"{name}: <b>{shown}</b> — {explain.format(v=inline)}")
    if s.pe is not None:
        ratio_lines.append(f"P/E: <b>{f.number(s.pe, 1)}</b> — giá trị công ty bằng {f.number(s.pe, 1)} năm lợi nhuận")
    if s.pb is not None:
        ratio_lines.append(f"P/B: <b>{f.number(s.pb, 2)}</b> — giá trị công ty so với vốn chủ sở hữu")
    if ratio_lines:
        basis = "năm gần nhất" if s.annual else "4 quý gần nhất"
        lines += ["", f"<b>Chỉ số</b> (tính trên {basis})", *ratio_lines]
        if s.price is not None and (s.pe is not None or s.pb is not None):
            when = f" ngày {f.day(s.price_date)}" if s.price_date else ""
            lines.append(f"<i>P/E, P/B theo giá {f.price(s.price)} đ{when}.</i>")

    lines += [
        "",
        "Lợi nhuận = lợi nhuận sau thuế của cổ đông công ty mẹ. Nguồn: Vietcap.",
        wording.DISCLAIMER,
    ]
    return "\n".join(lines)


RATIO_TERMS = {
    "roe": "roe",
    "roa": "roa",
    "gross_margin": "biengop",
    "net_margin": "bienrong",
    "nim": "nim",
    "npl": "noxau",
    "casa": "casa",
    "debt_to_equity": "no_vcsh",
}


def bctc_terms(s: financials.FinancialSnapshot) -> list[str]:
    """Thuật ngữ xuất hiện trong tin nhắn — cho nút “Giải thích”."""
    keys = [RATIO_TERMS[k] for k in RATIO_TEXT if k in s.ratios]
    keys += [k for k, v in (("pe", s.pe), ("pb", s.pb)) if v is not None]
    if not s.annual:
        keys.append("ttm")
    return keys


def _latest_price(ticker: str) -> tuple[float | None, object]:
    try:
        df = market.load_prices(ticker)
    except Exception:  # không có giá vẫn hiện được BCTC, chỉ thiếu P/E, P/B
        log.info("Không đọc được giá %s cho /bctc", ticker, exc_info=True)
        return None, None
    if df is None or df.empty:
        return None, None
    last = df.iloc[-1]
    return float(last["close"]), last["date"].date()


async def bctc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    if not context.args:
        await msg.reply_text(USAGE, parse_mode=ParseMode.HTML)
        return
    text = context.args[0]
    r = market.resolve(text)
    ticker = r.ticker or (text.strip().upper() if financials.has_financials(text.strip().upper()) else None)
    if ticker is None:
        await msg.reply_text(not_found_text(text, r).replace("/gia ", "/bctc "), parse_mode=ParseMode.HTML)
        return
    price, price_date = _latest_price(ticker) if r.ticker else (None, None)
    snap = financials.snapshot(ticker, price=price, price_date=price_date)
    if snap is None:
        await msg.reply_text(
            f"Chưa có báo cáo tài chính của <b>{html.escape(ticker)}</b> "
            "(quỹ ETF, chứng quyền hoặc mã chưa được cập nhật).",
            parse_mode=ParseMode.HTML,
        )
        return
    await msg.reply_text(bctc_text(snap), parse_mode=ParseMode.HTML, reply_markup=explain_button(bctc_terms(snap)))
    log.info("bctc user=%s ticker=%s", update.effective_user.id if update.effective_user else "?", ticker)
