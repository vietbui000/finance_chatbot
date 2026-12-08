"""Danh sách kiểm tra /kiemtra (ARCHITECTURE §8.4) — ✅/⚠️/❌ cho từng mặt rủi ro của một mã. Không import telegram.

Dựa trên cùng dữ liệu với /tongquan (bot/services/overview.py) + lịch sự kiện quyền sắp tới.

| Mục         | ✅                         | ⚠️                                   | ❌                          |
|-------------|----------------------------|--------------------------------------|-----------------------------|
| Thanh khoản | GTGD TB 20 phiên ≥ 5 tỷ    | 1–5 tỷ                               | < 1 tỷ                      |
| Trạng thái  | không thấy tin cảnh báo    |                                      | tin cảnh báo/kiểm soát 90 ngày |
| Biến động   | dao động < 2,5%, sụt < 30% | dao động ≥ 2,5% hoặc sụt ≥ 30%       | dao động ≥ 3,5% hoặc sụt ≥ 50% |
| Lịch sử     | ≥ 1 năm                    | < 1 năm                              |                             |
| Tin tức     | có tin ✅ trong 30 ngày     | chỉ có tin 🟢/⚪                       |                             |
| Định giá    | P/E ≤ 1,5 × trung vị ngành | P/E > 1,5 × ngành, hoặc đang lỗ      |                             |
| Thống kê    | không thuộc nhóm 20% xấu nhất | 1–2 dấu hiệu (signals.py)     | ≥ 3 dấu hiệu                |
| Sự kiện     | (thông tin) GDKHQ trong 30 ngày, mùa công bố KQKD          |                             |

Cỡ vị thế: chỉ hiện **công thức** với con số người dùng tự nhập (mặc định 2% vốn, cắt lỗ −7%) — không phải lời khuyên.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from bot.services import lights as L
from bot.services import overview as OV
from core import calendar, paths
from core.storage import Storage, get_cached_storage
from pipelines import credibility as C

OK, WARN, BAD, INFO = "ok", "warn", "bad", "info"
ICON = {OK: "✅", WARN: "⚠️", BAD: "❌", INFO: "ℹ️"}
EVENT_DAYS = 30
PE_RICH = 1.5
EARNINGS_DEADLINE = 45  # ngày sau cuối quý — hạn công bố BCTC quý hợp nhất (TT 96/2020)
DEFAULT_RISK, DEFAULT_STOP = 2.0, 7.0
SIGNALS_BAD = 3  # ≥ 3 dấu hiệu thống kê → ❌ (trên dữ liệu 08/12/2026: ~10% số mã đủ thanh khoản)
CA_KIND = {
    "cash_dividend": "cổ tức tiền",
    "stock_dividend": "cổ tức cổ phiếu",
    "bonus": "cổ phiếu thưởng",
    "rights": "quyền mua cổ phiếu",
    "esop": "phát hành ESOP",
}


@dataclass(frozen=True)
class Item:
    status: str
    title: str
    detail: str

    @property
    def icon(self) -> str:
        return ICON[self.status]


@dataclass(frozen=True)
class Sizing:
    risk_pct: float  # % tổng vốn chấp nhận mất
    stop_pct: float  # % cắt lỗ
    max_weight: float  # % tổng vốn
    stop_in_days: float | None  # mức cắt lỗ bằng bao nhiêu "phiên dao động bình thường"


@dataclass
class Checklist:
    overview: OV.Overview
    items: list[Item] = field(default_factory=list)
    sizing: Sizing | None = None

    def count(self, status: str) -> int:
        return sum(i.status == status for i in self.items)


def sizing(risk_pct: float, stop_pct: float, vol20: float | None = None) -> Sizing:
    """Tỉ trọng tối đa = % vốn chấp nhận mất ÷ % cắt lỗ."""
    if not (0 < risk_pct <= 100 and 0 < stop_pct <= 100):
        raise ValueError("Tỉ lệ phải trong khoảng (0, 100]")
    w = min(100.0, risk_pct / stop_pct * 100)
    return Sizing(risk_pct, stop_pct, w, stop_pct / vol20 if vol20 else None)


def upcoming_actions(ticker: str, today: date, storage: Storage) -> list[tuple[date, str]]:
    """Sự kiện quyền có ngày GDKHQ trong EVENT_DAYS ngày tới: [(ngày, mô tả)]."""
    key = paths.corporate_actions(ticker)
    if not storage.exists(key):
        return []
    df = storage.read_parquet(key, columns=["ex_date", "kind", "title"])
    ex = pd.to_datetime(df["ex_date"]).dt.date
    m = (ex >= today) & (ex <= today + timedelta(days=EVENT_DAYS))
    out = []
    for d, kind, title in zip(ex[m], df.loc[m, "kind"], df.loc[m, "title"], strict=True):
        out.append((d, CA_KIND.get(kind) or str(title or kind)))
    return sorted(out)


def _quarter_end(today: date) -> tuple[date, int, int]:
    """Cuối quý gần nhất đã qua (ngày, quý, năm)."""
    q = (today.month - 1) // 3  # quý hiện tại − 1
    year = today.year if q else today.year - 1
    q = q or 4
    end = date(year, 3 * q, 1) + pd.offsets.MonthEnd(0)
    return pd.Timestamp(end).date(), q, year


def earnings_due(o: OV.Overview, today: date) -> str | None:
    """ "Sắp công bố KQKD Q4/2026 (hạn chậm nhất 14/02)" khi quý vừa kết thúc chưa có BCTC trong hệ thống."""
    fs = o.financial
    if fs is None or fs.annual:
        return None
    end, q, year = _quarter_end(today)
    deadline = end + timedelta(days=EARNINGS_DEADLINE)
    if today > deadline or fs.label == f"Q{q}/{year}":
        return None
    return (
        f"mùa công bố KQKD Q{q}/{year} (hạn chậm nhất {deadline:%d/%m}) — giá thường dao động mạnh quanh ngày công bố"
    )


def items(o: OV.Overview, actions: list[tuple[date, str]], today: date) -> list[Item]:
    r = o.risk
    out: list[Item] = []

    # Thanh khoản
    v = r.avg_value_20 if r else None
    if v is None:
        out.append(Item(INFO, "Thanh khoản", "chưa đủ dữ liệu"))
    else:
        text = f"GTGD trung bình 20 phiên ~{v / 1e9:.1f} tỷ đồng".replace(".", ",")
        if v < L.VALUE_VERY_LOW:
            out.append(Item(BAD, "Thanh khoản", text + " — rất thấp: có thể khó bán, phải chấp nhận giá xấu"))
        elif v < L.VALUE_LOW:
            out.append(Item(WARN, "Thanh khoản", text + " — thấp: khó bán nhanh khi cần"))
        else:
            out.append(Item(OK, "Thanh khoản", text))

    # Trạng thái giao dịch
    if o.trading_status_news:
        out.append(
            Item(
                BAD,
                "Trạng thái",
                f"có tin về diện cảnh báo/kiểm soát/hạn chế giao dịch trong {OV.STATUS_DAYS} ngày — "
                f"có thể không được vay ký quỹ; xem /tin {o.ticker}",
            )
        )
    else:
        out.append(Item(OK, "Trạng thái", f"không thấy tin cảnh báo/kiểm soát trong {OV.STATUS_DAYS} ngày"))

    # Biến động
    if r is None or r.vol20 is None:
        out.append(Item(INFO, "Biến động", "chưa đủ dữ liệu"))
    else:
        parts = [f"dao động ±{r.vol20:.1f}%/ngày".replace(".", ",")]
        dd = r.max_drawdown_1y
        if dd is not None:
            parts.append(f"sụt giảm lớn nhất 1 năm {dd:.0f}%")
        left = r.loss_in_bad_month(OV.DEFAULT_AMOUNT)
        if left is not None:
            parts.append(f"10 triệu → tháng xấu (1/20) còn ~{left / 1e6:.1f} triệu".replace(".", ","))
        bad = r.vol20 >= L.VOL_HIGH or (dd is not None and dd <= L.DD_HIGH)
        warn = r.vol20 >= L.VOL_MID or (dd is not None and dd <= L.DD_MID)
        out.append(Item(BAD if bad else WARN if warn else OK, "Biến động", " · ".join(parts)))
        if r.sessions < 252:
            out.append(Item(WARN, "Lịch sử", f"mới có {r.sessions} phiên — số liệu rủi ro kém tin cậy"))

    # Tin tức
    n = o.news
    if n is None:
        out.append(Item(INFO, "Tin tức", f"không có tin quan trọng trong {OV.NEWS_DAYS} ngày"))
    elif n.tier == C.OFFICIAL:
        out.append(Item(OK, "Tin tức", f"có tin ✅ chính thức gần đây ({n.published_at:%d/%m})"))
    else:
        out.append(
            Item(
                WARN, "Tin tức", f"tin quan trọng gần đây chỉ từ nguồn {C.BADGE[n.tier]} — đối chiếu với tin chính thức"
            )
        )

    # Định giá
    fs = o.financial
    sector_pe = o.market.sector_pe if o.market else None
    if fs is None:
        out.append(Item(INFO, "Định giá", "chưa có BCTC"))
    elif fs.profit_ttm is not None and fs.profit_ttm < 0:
        out.append(Item(WARN, "Định giá", "đang lỗ 4 quý gần nhất — P/E không có ý nghĩa"))
    elif fs.pe and sector_pe:
        word = "cao hơn nhiều" if fs.pe > PE_RICH * sector_pe else "không cao hơn nhiều"
        text = f"P/E {fs.pe:.1f} — {word} so với trung vị ngành ({sector_pe:.1f})".replace(".", ",")
        out.append(Item(WARN if fs.pe > PE_RICH * sector_pe else OK, "Định giá", text))
    elif fs.pe:
        out.append(Item(INFO, "Định giá", f"P/E {fs.pe:.1f} (chưa có số liệu ngành để so)".replace(".", ",")))
    else:
        out.append(Item(INFO, "Định giá", "chưa tính được P/E"))

    # Dấu hiệu thống kê đã kiểm chứng (GĐ 7)
    sg = o.signals
    if not sg.applicable:
        out.append(
            Item(INFO, "Thống kê", "không đánh giá — chỉ áp dụng cho mã đủ thanh khoản (≥ 5 tỷ/phiên) đang giao dịch")
        )
    elif not sg.flagged:
        out.append(
            Item(OK, "Thống kê", f"không thuộc nhóm 20% có lịch sử kém nhất ở {sg.checked} dấu hiệu đã kiểm chứng")
        )
    else:
        detail = "; ".join(f"{s.label} ({s.evidence()})" for s in sg.flagged)
        out.append(Item(BAD if len(sg.flagged) >= SIGNALS_BAD else WARN, "Thống kê", detail))

    # Sự kiện sắp tới
    ev = [f"GDKHQ {d:%d/%m}: {desc}" for d, desc in actions[:2]]
    if (e := earnings_due(o, today)) is not None:
        ev.append(e)
    if ev:
        out.append(Item(INFO, "Sắp tới", "; ".join(ev)))
    return out


def build(
    ticker: str,
    storage: Storage | None = None,
    today: date | None = None,
    risk_pct: float = DEFAULT_RISK,
    stop_pct: float = DEFAULT_STOP,
) -> Checklist | None:
    """None nếu mã không có dữ liệu giá."""
    storage = storage or get_cached_storage()
    today = today or calendar.now().date()
    o = OV.build(ticker, storage, today)
    if o is None:
        return None
    actions = OV._safe("sự kiện", upcoming_actions, ticker, today, storage) or []
    cl = Checklist(o, items(o, actions, today))
    cl.sizing = sizing(risk_pct, stop_pct, o.risk.vol20 if o.risk else None)
    return cl
