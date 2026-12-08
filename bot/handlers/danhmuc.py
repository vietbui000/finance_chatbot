"""/danhmuc — danh mục **tự nhập** (mã + khối lượng) và phân tích rủi ro (ARCHITECTURE §8.4, §10.2).

/danhmuc                        xem phân tích
/danhmuc FPT 1000 VCB 500       ghi khối lượng (ghi đè; 0 = bỏ mã)
/danhmuc xoa FPT                bỏ mã; /danhmuc xoa — bỏ cả danh mục
/danhmuc phanbo [mã…] [vốn]     chia tỉ trọng theo rủi ro (danh mục đã nhập hoặc các mã gõ kèm)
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
from bot.services import allocation as AC
from bot.services import market
from bot.services import portfolio as PF
from bot.services import users as U
from ml import allocation as AL

log = logging.getLogger(__name__)

USAGE = (
    "💼 <b>Danh mục tự nhập</b> — bot chỉ lưu mã và khối lượng bạn gõ, không kết nối tài khoản chứng khoán.\n\n"
    "• Nhập/sửa: <code>/danhmuc FPT 1000 VCB 500</code> (khối lượng cổ phiếu; 0 = bỏ mã)\n"
    "• Xem phân tích: <code>/danhmuc</code>\n"
    "• Bỏ mã: <code>/danhmuc xoa FPT</code> · bỏ cả danh mục: <code>/danhmuc xoa</code>\n"
    "• Chia tỉ trọng theo rủi ro: <code>/danhmuc phanbo</code> hoặc <code>/danhmuc phanbo FPT VCB HPG MWG</code>\n"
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
        "⚖️ Chia tỉ trọng theo rủi ro cho các mã này: /danhmuc phanbo",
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


# ---------- /danhmuc phanbo ----------
PHANBO = ("phanbo", "phânbổ", "phan_bo", "phanbổ")
METHOD_LABEL = {
    "current": "Hiện tại",
    "equal": "Chia đều",
    "inverse_vol": "Theo dao động",
    "risk_parity": "Cân bằng RR",
}
METHOD_SHORT = {"current": "Hiện", "equal": "Đều", "inverse_vol": "D.động", "risk_parity": "C.bằng"}
_CAPITAL_RE = re.compile(r"^(\d+(?:[.,]\d+)?)(tr|trieu|triệu|ty|tỷ|tỉ)$", re.IGNORECASE)
PHANBO_USAGE = (
    "⚖️ <b>Chia tỉ trọng theo rủi ro</b>\n"
    "• Cho danh mục đã nhập: <code>/danhmuc phanbo</code>\n"
    "• Cho các mã bất kỳ: <code>/danhmuc phanbo FPT VCB HPG MWG</code>\n"
    "• Kèm số vốn: <code>/danhmuc phanbo FPT VCB HPG MWG 200tr</code> (mặc định 100 triệu)"
)


def parse_capital(s: str) -> float | None:
    """ "200tr" → 2e8, "1,5ty" → 1,5e9, "150000000" → 1,5e8; không phải số vốn → None."""
    m = _CAPITAL_RE.match(s.strip())
    if m:
        num = float(m.group(1).replace(",", "."))
        return num * (1e6 if m.group(2).lower().startswith("tr") else 1e9)
    digits = re.sub(r"[.,]", "", s)
    return float(digits) if digits.isdigit() and float(digits) >= 1e6 else None


def _pct0(w: float) -> str:
    return f"{w * 100:.0f}%"


def allocation_text(p: AC.Plan) -> str:
    keys = [m.key for m in p.methods]
    head = f"{'Mã':<5}" + "".join(f"{METHOD_SHORT[k]:>8}" for k in keys)
    rows = [f"{t:<5}" + "".join(f"{_pct0(p.method(k).weights[t]):>8}" for k in keys) for t in p.tickers]
    lines = [
        f"⚖️ <b>Chia tỉ trọng theo rủi ro</b> — {len(p.tickers)} mã, giá phiên {p.date:%d/%m/%Y}",
        "",
        "<pre>" + "\n".join([head, *rows]) + "</pre>",
        "• <b>Đều</b>: mỗi mã bằng nhau",
        "• <b>D.động</b>: mã dao động mạnh nhận ít tiền hơn (∝ 1/dao động)",
        "• <b>C.bằng</b>: cân bằng rủi ro — mỗi mã góp phần rủi ro bằng nhau, tính cả việc các mã đi cùng nhau",
    ]
    cap = f"{p.ticker_cap * 100:.1f}".replace(".0", "").replace(".", ",")
    note = f" (ít mã nên nới từ {AL.TICKER_CAP:.0%})" if p.ticker_cap > AL.TICKER_CAP + 1e-9 else ""
    lines.append(f"• Mỗi mã tối đa {cap}%{note}, mỗi ngành tối đa {AL.SECTOR_CAP:.0%} nếu đủ ngành")
    lines += ["", f"📉 <b>Một tháng xấu</b> (1/20 tháng) với {_m(p.capital)}, theo dữ liệu 3 năm qua:"]
    for m in p.methods:
        if m.var95_month is None:
            continue
        left = p.capital * (1 + m.var95_month / 100)
        lines.append(f"• {METHOD_LABEL[m.key]}: còn ~{_m(left)} ({f.pct(m.var95_month, 0)})")
    rp = p.method("risk_parity")
    lines += [
        "",
        f"💰 Theo cân bằng rủi ro với {_m(p.capital)}: "
        + " · ".join(f"{t} {_m(p.capital * rp.weights[t])}" for t in p.tickers),
        "",
        evidence_text(),
    ]
    if p.short_history:
        lines.append("Chưa đủ lịch sử giá để tính: " + ", ".join(p.short_history))
    if p.missing:
        lines.append("Không có dữ liệu giá: " + ", ".join(html.escape(t) for t in p.missing))
    lines += [
        "",
        "<i>Phép tính chỉ dựa trên dao động và tương quan trong quá khứ — không dự báo mã nào tăng. "
        "Chia tỉ trọng giảm rủi ro dồn vào một mã, không làm danh mục hết lỗ khi cả thị trường giảm.</i>",
        wording.DISCLAIMER,
    ]
    return "\n".join(lines)


def evidence_text(e: AC.Evidence = AC.EVIDENCE) -> str:
    return (
        f"📊 <b>Kiểm chứng {e.period}</b> ({e.draws} danh mục ngẫu nhiên {e.names} mã mỗi năm, cân lại mỗi tháng, "
        f"đã trừ phí): sụt giảm lớn nhất trong năm (trung vị) — chia đều {f.pct(e.dd_equal, 0)}, theo dao động "
        f"{f.pct(e.dd_inverse_vol, 0)}, cân bằng RR {f.pct(e.dd_risk_parity, 0)}. Chia theo dao động sụt ít hơn "
        f"chia đều ở {e.iv_better_dd:.0f}% số danh mục và {e.years_better} năm — mức giảm nhỏ nhưng đều đặn; cân bằng "
        f"RR không hơn chia theo dao động vì cổ phiếu VN thường lên xuống cùng nhau. Năm {e.crash_year} vẫn sụt "
        f"{f.pct(e.crash_equal, 0)} (chia đều) và {f.pct(e.crash_inverse_vol, 0)} (theo dao động): chia tỉ trọng "
        f"không chặn được lỗ khi cả thị trường giảm."
    )


async def _phanbo(update: Update, uid: int, args: list[str]) -> None:
    msg = update.effective_message
    capital = None
    names: list[str] = []
    for a in args:
        c = parse_capital(a)
        if c is not None:
            capital = c
        else:
            names.append(a.strip().upper())
    quantities = None
    if not names:
        holdings = await asyncio.to_thread(U.holdings, uid)
        if not holdings:
            await msg.reply_text(PHANBO_USAGE, parse_mode=ParseMode.HTML)
            return
        quantities = {h.ticker: h.quantity for h in holdings}
        names = list(quantities)
    bad = []
    for t in names:
        r = await asyncio.to_thread(market.resolve, t)
        if r.ticker is None:
            bad.append(html.escape(t) + (f" (có phải: {', '.join(r.suggestions)}?)" if r.suggestions else ""))
    if bad:
        await msg.reply_text("Không tìm thấy mã: " + "; ".join(bad), parse_mode=ParseMode.HTML)
        return
    plan = await asyncio.to_thread(AC.build, names, quantities, capital)
    if plan is None:
        await msg.reply_text(
            f"Cần ít nhất {AC.MIN_NAMES} mã có đủ 6 tháng lịch sử giá để chia tỉ trọng.\n\n{PHANBO_USAGE}",
            parse_mode=ParseMode.HTML,
        )
        return
    await msg.reply_text(
        allocation_text(plan), parse_mode=ParseMode.HTML, reply_markup=explain_button(["dadanghoa", "tuongquan", "var"])
    )
    log.info("danhmuc phanbo user=%s n=%d", uid, len(plan.tickers))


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

    if args[0].lower() in PHANBO:
        await _phanbo(update, uid, args[1:])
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
