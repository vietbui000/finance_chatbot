"""Dựng lại giá gốc (chưa điều chỉnh) + cờ trần/sàn (ARCHITECTURE §4.1, PROJECT_PLAN GĐ1).

Vietcap chỉ trả giá **đã điều chỉnh**. Cách Vietcap điều chỉnh (kiểm chứng 07/12/2026):
    giá điều chỉnh = giá gốc × tích các hệ số f của những sự kiện có GDKHQ sau ngày đó,
    f = giá tham chiếu ngày GDKHQ / giá đóng cửa phiên trước, **làm tròn 4 chữ số thập phân**,
    giá tham chiếu theo công thức của sở: (P − cổ tức tiền + r × giá quyền mua) / (1 + b + r).
Phát hành ESOP, riêng lẻ, sáp nhập... không điều chỉnh.

Đi ngược từ phiên mới nhất (giá gốc = giá điều chỉnh) qua từng ngày GDKHQ:
1. Tính f theo công thức (có nhiều f làm tròn hợp lệ → chọn f để giá gốc rơi vào bước giá).
2. **Kiểm chứng:** giá gốc phải là bội số của bước giá (HOSE 10/50/100 đ, HNX/UPCOM 100 đ).
   Không khớp → dò f trong ±0,3%; vẫn không khớp → thử f = 1 (Vietcap chưa áp sự kiện
   mới nhất, gặp ở MFS 11/2026).
3. Đoạn không kiểm chứng được: để trống giá gốc (không đoán), nhưng vẫn đi tiếp bằng f công thức
   — các đoạn cũ hơn được kiểm tra độc lập.

Sàn của từng giai đoạn suy từ sự kiện chuyển sàn (vd. VIX: HNX → HOSE 01/2021) — bước giá
và biên độ theo sàn lúc đó. Nguồn ghi sai sàn → sửa tay trong `config/exchange_overrides.yaml`.

Kết quả processed/prices_unadjusted/{MÃ}.parquet:
    date, open, high, low, close (gốc), adj_close, factor (adj = gốc × factor), exchange,
    verified, ref, ceiling, floor, at_ceiling, at_floor
Cờ trần/sàn chỉ tính cho HOSE, HNX (giá tham chiếu = giá đóng cửa phiên trước), từ 2014
(biên độ hiện hành ±7% / ±10%), bỏ phiên đầu tiên và phiên sau khi ngừng giao dịch dài.
Trần/sàn cách tham chiếu ít nhất 1 bước giá; HOSE trước 12/09/2016 dùng bước giá cũ (100/500/1.000 đ).
UPCOM: tham chiếu là giá bình quân phiên trước — chưa có dữ liệu nên để trống.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from core import paths
from core.config import ROOT_DIR
from core.storage import Storage, get_storage
from pipelines import corporate_actions as CA

log = logging.getLogger(__name__)

ROUND = 4  # số chữ số thập phân Vietcap dùng cho hệ số điều chỉnh
NEAR = 3  # thử f ± 3 bậc làm tròn quanh công thức
SEARCH = 30  # dò f ± 30 bậc (±0,3%) khi công thức không khớp
FIT_MIN = 0.95  # tỉ lệ phiên nằm trên bước giá để coi là khớp
FIT_ROWS = 60  # số phiên (gần GDKHQ nhất) dùng để kiểm chứng một đoạn
FIT_MIN_ROWS = 3  # đoạn ngắn hơn: không đủ bằng chứng
MAX_PARTS = 4  # thử bỏ bớt sự kiện cùng ngày khi có tối đa chừng này sự kiện
BANDS = {"HOSE": 0.07, "HNX": 0.10}
BAND_SINCE = pd.Timestamp("2014-01-01")
HALT_DAYS = 30  # phiên sau khoảng nghỉ dài hơn (ngày lịch) có biên độ riêng → không gắn cờ
# Vietcap điều chỉnh lịch sử ngay từ sáng ngày GDKHQ, trước khi phiên đó chốt (BID 08/12/2026):
# sự kiện có GDKHQ trong chừng này ngày lịch sau phiên cuối có thể đã được áp.
PREAPPLIED_DAYS = 7
PREAPPLIED = "Vietcap đã áp trước phiên GDKHQ"
# HOSE đổi bước giá khi chuyển hệ thống giao dịch 12/09/2016 (kiểm trên dữ liệu: trước ngày này
# mọi giá < 10.000 đ đều là bội số 100 đ). Trước đó: < 50.000 đ: 100; < 100.000 đ: 500; còn lại 1.000.
HOSE_NEW_TICKS_SINCE = pd.Timestamp("2016-09-12")
IO_WORKERS = 16

# Trạng thái từng sự kiện
FORMULA = "công thức"
SEARCHED = "dò"
PARTIAL = "Vietcap bỏ sót sự kiện cùng ngày"
NOT_APPLIED = "Vietcap chưa điều chỉnh"
UNVERIFIED = "không kiểm chứng được"
FEW_ROWS = "ít dữ liệu"


Exchange = str | None | np.ndarray  # một sàn cho cả chuỗi, hoặc mảng sàn theo từng phiên


def tick(price: np.ndarray | float, exchange: Exchange) -> np.ndarray:
    """Bước giá. Không rõ sàn: 10 đ (bội số chung của mọi sàn, kiểm chứng yếu hơn)."""
    p = np.asarray(price, dtype=float)
    ex = np.broadcast_to(np.asarray(exchange, dtype=object), p.shape)
    hose = np.where(p < 10_000, 10.0, np.where(p < 50_000, 50.0, 100.0))
    return np.where(ex == "HOSE", hose, np.where((ex == "HNX") | (ex == "UPCOM"), 100.0, 10.0))


def limit_tick(price: np.ndarray, exchange: np.ndarray, dates: np.ndarray) -> np.ndarray:
    """Bước giá theo ngày, dùng cho trần/sàn: HOSE trước 12/09/2016 dùng bước giá cũ."""
    p = np.asarray(price, dtype=float)
    t = tick(p, exchange)
    old = (np.asarray(exchange, dtype=object) == "HOSE") & (dates < HOSE_NEW_TICKS_SINCE.to_datetime64())
    old_t = np.where(p < 50_000, 100.0, np.where(p < 100_000, 500.0, 1_000.0))
    return np.where(old, old_t, t)


def on_grid(price: np.ndarray, exchange: Exchange) -> np.ndarray:
    p = np.asarray(price, dtype=float)
    t = tick(p, exchange)
    return np.abs(p - np.round(p / t) * t) < 0.5


def fit(values: np.ndarray, exchange: Exchange, f: float) -> float:
    if len(values) == 0 or f <= 0:
        return 0.0
    return float(on_grid(values / f, exchange).mean())


def ref_factor(prev: float, a: dict) -> float:
    """Giá tham chiếu ngày GDKHQ / giá đóng cửa phiên trước (chưa làm tròn)."""
    return (prev - a["cash"] + a["ratio_r"] * a["price_r"]) / (prev * (1 + a["ratio_b"] + a["ratio_r"]))


def _combine(parts: list[dict]) -> dict:
    """Tham số công thức giá tham chiếu từ các sự kiện cùng ngày GDKHQ."""
    a = {"cash": 0.0, "ratio_b": 0.0, "ratio_r": 0.0, "price_r": 0.0, "rights_unknown": False, "parts": parts}
    for p in parts:
        if p["kind"] == CA.CASH_DIVIDEND:
            a["cash"] += p["cash"]
        elif p["kind"] in (CA.STOCK_DIVIDEND, CA.BONUS):
            a["ratio_b"] += p["ratio"]
        elif p["kind"] == CA.RIGHTS:
            a["ratio_r"] += p["ratio"]
            if p["price"] is None:
                a["rights_unknown"] = True
            else:
                a["price_r"] = p["price"]
    return a


def actions_by_day(actions: pd.DataFrame | None) -> dict[pd.Timestamp, dict]:
    """Gộp các sự kiện điều chỉnh giá theo ngày GDKHQ (giữ danh sách từng sự kiện trong `parts`)."""
    if actions is None or actions.empty:
        return {}
    # Vietcap có khi ghi một sự kiện hai lần (khác id, nội dung y hệt — GAS 28/08/2025 thưởng 3%):
    # cộng cả hai sẽ sai hệ số, nên bỏ bản trùng. So cả tiêu đề: hai đợt cổ tức cùng ngày, cùng
    # số tiền vẫn là hai sự kiện thật (BID 07/11/2019: cổ tức năm 2017 và năm 2018, mỗi đợt 700 đ).
    keys = ["ex_date", "kind", "ratio", "cash", "rights_price", "title"]
    actions = actions.drop_duplicates(subset=keys)
    parts: dict[pd.Timestamp, list[dict]] = {}
    for r in actions.itertuples():
        if r.kind not in CA.ADJUSTING or pd.isna(r.ex_date):
            continue
        if r.kind == CA.CASH_DIVIDEND and not r.cash:
            continue
        if r.kind != CA.CASH_DIVIDEND and not r.ratio:
            continue
        price = None if pd.isna(r.rights_price) else float(r.rights_price)
        parts.setdefault(pd.Timestamp(r.ex_date), []).append(
            {"kind": r.kind, "ratio": float(r.ratio), "cash": float(r.cash), "price": price}
        )
    return {d: _combine(p) for d, p in parts.items()}


def _subsets(a: dict) -> list[dict]:
    """Các tổ hợp con (khác rỗng, khác đầy đủ) của sự kiện cùng ngày — lớn trước."""
    parts = a["parts"]
    if len(parts) < 2 or len(parts) > MAX_PARTS:
        return []
    out = []
    for k in range(len(parts) - 1, 0, -1):
        out += [_combine(list(c)) for c in itertools.combinations(parts, k)]
    return out


def _rounded(prev_adj: float, a: dict) -> tuple[float, float]:
    """(f gần đúng theo công thức, f làm tròn tự nhất quán có giá gốc gần bước giá nhất)."""
    if a["rights_unknown"]:
        # Không có giá quyền mua: thường là mệnh giá 10.000 đ — chỉ dùng làm điểm xuất phát để dò.
        a = {**a, "price_r": 10_000.0}
    # prev_adj = P × f ⇒ giải P gần đúng từ công thức, rồi lấy các f làm tròn quanh đó.
    p = prev_adj * (1 + a["ratio_b"] + a["ratio_r"]) + a["cash"] - a["ratio_r"] * a["price_r"]
    f0 = round(ref_factor(p, a), ROUND) if p > 0 else 1.0
    step = 10.0**-ROUND
    near = [round(f0 + k * step, ROUND) for k in range(-NEAR, NEAR + 1)]
    consistent = [f for f in near if f > 0 and round(ref_factor(prev_adj / f, a), ROUND) == f]

    def grid_dist(f: float) -> float:
        x = prev_adj / f / 10
        return abs(x - round(x))

    return f0, min(consistent or [f0], key=grid_dist)


def _choose(seg: np.ndarray, prev_adj: float, a: dict, exchange: Exchange) -> tuple[float, str, dict]:
    """Hệ số f cho một ngày GDKHQ, kiểm chứng bằng đoạn giá ngay trước nó (`seg`, đã chia các f sau).

    Trả (f, trạng thái, tham số sự kiện đã dùng). Thứ tự thử: công thức đủ sự kiện → bỏ bớt
    sự kiện cùng ngày (Vietcap bỏ sót, vd. MCH 09/01/2026 không tính đợt thưởng 1,03%) → dò
    ±0,3% → f = 1 (chưa điều chỉnh).
    """
    f0, best = _rounded(prev_adj, a)
    if len(seg) < FIT_MIN_ROWS:
        return best, FEW_ROWS, a
    if not a["rights_unknown"] and fit(seg, exchange, best) >= FIT_MIN:
        return best, FORMULA, a
    for sub in _subsets(a):
        if sub["rights_unknown"]:
            continue
        _, f = _rounded(prev_adj, sub)
        if fit(seg, exchange, f) >= FIT_MIN:
            return f, PARTIAL, sub
    step = 10.0**-ROUND
    wide = [round(f0 + k * step, ROUND) for k in range(-SEARCH, SEARCH + 1)]
    found = max(wide, key=lambda f: (fit(seg, exchange, f), -abs(f - f0)))
    if fit(seg, exchange, found) >= FIT_MIN:
        return found, SEARCHED, a
    if fit(seg, exchange, 1.0) >= FIT_MIN:
        return 1.0, NOT_APPLIED, a
    return best, UNVERIFIED, a


@dataclass
class Rebuild:
    prices: pd.DataFrame
    events: list[tuple[str, str, float]]  # (ngày GDKHQ, trạng thái, f)

    @property
    def verified_share(self) -> float:
        return float(self.prices["verified"].mean()) if len(self.prices) else 0.0


def exchange_history(dates: np.ndarray, actions: pd.DataFrame | None, current: str | None) -> np.ndarray:
    """Sàn của từng phiên: sàn hiện tại, lùi qua các lần chuyển sàn (sự kiện MOVE).

    Sàn trước một lần chuyển lấy từ sự kiện huỷ niêm yết gần ngày chuyển (vd. VIX: huỷ trên
    HNX 29/12/2020, niêm yết HOSE 08/01/2021). Không tìm được → None (không rõ sàn).
    """
    out = np.full(len(dates), current, dtype=object)
    if actions is None or actions.empty:
        return out
    ev = actions[actions["ex_date"].notna()]
    moves = ev[ev["kind"] == CA.MOVE]
    delist = ev[(ev["kind"] == CA.DELISTING) & ev["exchange"].notna()]
    window = pd.Timedelta(days=90)
    changes: list[tuple[pd.Timestamp, str | None]] = []  # (ngày, sàn của các phiên trước ngày đó)
    for m in moves.itertuples():
        near = delist[(delist["ex_date"] - m.ex_date).abs() <= window]
        near = near[near["exchange"] != m.exchange]
        changes.append((m.ex_date, near["exchange"].iloc[0] if len(near) else None))
    # Huỷ niêm yết không kèm chuyển sàn (rời hẳn rồi niêm yết lại, vd. NHH: huỷ UPCOM 12/2019,
    # sau đó lên HOSE): các phiên trước đó thuộc sàn bị huỷ.
    for d in delist.itertuples():
        if not ((moves["ex_date"] - d.ex_date).abs() <= window).any():
            changes.append((d.ex_date, d.exchange))
    for day, before in sorted(changes, key=lambda c: c[0], reverse=True):
        out[dates < np.datetime64(day)] = before
    return out


OVERRIDES_FILE = ROOT_DIR / "config" / "exchange_overrides.yaml"
EXCHANGES = ("HOSE", "HNX", "UPCOM")


@lru_cache(maxsize=4)
def load_overrides(path: Path = OVERRIDES_FILE) -> dict[str, list[dict]]:
    """{mã: [{exchange, since, until, reason}]} — sàn sửa tay khi nguồn ghi sai."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) if Path(path).exists() else None
    out: dict[str, list[dict]] = {}
    for ticker, spans in (data or {}).items():
        for sp in spans:
            if sp.get("exchange") not in EXCHANGES or not sp.get("reason"):
                raise ValueError(f"{ticker}: cần exchange (HOSE/HNX/UPCOM) và reason — {sp}")
            out.setdefault(str(ticker).upper(), []).append(sp)
    return out


def apply_overrides(dates: np.ndarray, exch: np.ndarray, spans: list[dict]) -> np.ndarray:
    out = exch.copy()
    for sp in spans:
        m = np.ones(len(dates), dtype=bool)
        if sp.get("since"):
            m &= dates >= np.datetime64(pd.Timestamp(sp["since"]))
        if sp.get("until"):
            m &= dates < np.datetime64(pd.Timestamp(sp["until"]))
        out[m] = sp["exchange"]
    return out


def rebuild(
    adj: pd.DataFrame,
    actions: pd.DataFrame | None,
    exchange: str | None,
    overrides: list[dict] | None = None,
) -> Rebuild:
    """Giá gốc từ bảng giá điều chỉnh (date, open, high, low, close) và sự kiện quyền.

    `exchange` là sàn hiện tại; sàn các giai đoạn trước suy từ sự kiện chuyển sàn,
    rồi ghi đè bằng `overrides` (sàn sửa tay, xem `load_overrides`).
    """
    df = adj.sort_values("date").reset_index(drop=True)
    dates = pd.to_datetime(df["date"]).to_numpy()
    close = df["close"].to_numpy(dtype=float)
    n = len(df)
    exch = exchange_history(dates, actions, exchange)
    if overrides:
        exch = apply_overrides(dates, exch, overrides)
    factor = np.ones(n)
    seg_ok = np.zeros(n, dtype=bool)
    events: list[tuple[str, str, float]] = []

    acts = actions_by_day(actions)
    ex_days = [d for d in sorted(acts, reverse=True) if n and dates[0] < d.to_datetime64() <= dates[-1]]
    # Các đoạn giá nằm giữa hai ngày GDKHQ liên tiếp; đoạn mới nhất từ ex_days[0] tới cuối.
    c = 1.0  # tích các f của những sự kiện mới hơn đoạn đang xét

    # Sự kiện sắp tới (GDKHQ sau phiên cuối vài ngày): Vietcap có thể đã chia cả lịch sử cho f.
    # Thử "chưa áp" trước — giá đoạn cuối nằm trên bước giá thì giữ nguyên (trường hợp thường gặp).
    if n:
        last = pd.Timestamp(dates[-1])
        soon = [d for d in sorted(acts) if last < d <= last + pd.Timedelta(days=PREAPPLIED_DAYS)]
        tail = close[-FIT_ROWS:]
        for d in soon:
            if len(tail) < FIT_MIN_ROWS or fit(tail / c, exch[-FIT_ROWS:], 1.0) >= FIT_MIN:
                break
            f, status, _ = _choose(tail / c, close[-1] / c, acts[d], exch[-FIT_ROWS:])
            if status in (FORMULA, PARTIAL, SEARCHED):
                c *= f
                events.append((str(d.date()), PREAPPLIED, f))
                log.debug("GDKHQ %s: %s (f=%.4f)", d.date(), PREAPPLIED, f)

    def mark(lo: np.datetime64 | None, hi: np.datetime64 | None, ok: bool) -> None:
        m = np.ones(n, dtype=bool)
        if lo is not None:
            m &= dates >= lo
        if hi is not None:
            m &= dates < hi
        factor[m] = c
        seg_ok[m] = ok

    # Đoạn mới nhất: giá gốc = giá điều chỉnh, chỉ cần kiểm chứng.
    first_lo = ex_days[0].to_datetime64() if ex_days else None
    m_new = dates >= first_lo if first_lo is not None else np.ones(n, dtype=bool)
    newest, newest_ex = close[m_new][-FIT_ROWS:], exch[m_new][-FIT_ROWS:]
    mark(first_lo, None, len(newest) < FIT_MIN_ROWS or fit(newest, newest_ex, c) >= FIT_MIN)

    for i, ex in enumerate(ex_days):
        exn = ex.to_datetime64()
        lo = ex_days[i + 1].to_datetime64() if i + 1 < len(ex_days) else None
        before = dates < exn
        in_seg = before & (dates >= lo) if lo is not None else before
        prev_adj = close[before][-1] / c
        seg = close[in_seg][-FIT_ROWS:] / c
        # Giá tham chiếu (add_limits) vẫn theo đủ sự kiện: sở áp đủ, chỉ Vietcap có khi bỏ sót.
        f, status, _ = _choose(seg, prev_adj, acts[ex], exch[in_seg][-FIT_ROWS:])
        c *= f
        events.append((str(ex.date()), status, f))
        mark(lo, exn, status in (FORMULA, PARTIAL, SEARCHED, NOT_APPLIED))
        if status != FORMULA:
            log.debug("GDKHQ %s: %s (f=%.4f)", ex.date(), status, f)

    out = pd.DataFrame({"date": pd.to_datetime(df["date"])})
    for col in ("open", "high", "low", "close"):
        out[col] = np.where(seg_ok, df[col].to_numpy(dtype=float) / factor, np.nan)
    out["adj_close"] = close
    out["factor"] = factor
    out["exchange"] = exch
    out["verified"] = seg_ok & on_grid(np.nan_to_num(out["close"].to_numpy()), exch)
    out = add_limits(out, acts, exch)
    return Rebuild(out, events)


def _floor_tick(x: np.ndarray, exchange: np.ndarray, dates: np.ndarray) -> np.ndarray:
    t = limit_tick(x, exchange, dates)
    return np.floor(x / t + 1e-9) * t


def _ceil_tick(x: np.ndarray, exchange: np.ndarray, dates: np.ndarray) -> np.ndarray:
    t = limit_tick(x, exchange, dates)
    return np.ceil(x / t - 1e-9) * t


def _snap(x: np.ndarray, exchange: np.ndarray, dates: np.ndarray) -> np.ndarray:
    # Làm tròn 0,01 đ trước: giá đúng nửa bước không được lật chiều theo sai số dấu phẩy động
    # (±0,005 đ) — chạy lại phải cho cùng giá tham chiếu. Nửa bước làm tròn **lên** như sở
    # (MWG 16/06/2022 chia 1:1: 147.700 / 2 = 73.850 → tham chiếu 73.900, trần 79.000);
    # np.round làm tròn nửa về số chẵn (73.800) là sai.
    x = np.round(np.asarray(x, dtype=float), 2)
    t = limit_tick(x, exchange, dates)
    return np.floor(x / t + 0.5) * t


def add_limits(df: pd.DataFrame, acts: dict[pd.Timestamp, dict], exchange: np.ndarray) -> pd.DataFrame:
    """Giá tham chiếu, trần, sàn và cờ chạm trần/sàn (theo giá gốc đã kiểm chứng).

    `exchange`: sàn của từng phiên. Giá tham chiếu được làm tròn về bước giá trước khi
    tính trần/sàn (giá gốc dựng lại còn sai số dấu phẩy động cỡ 0,01 đ).
    Cổ phiếu giá thấp (biên độ nhỏ hơn một bước giá): trần/sàn = tham chiếu ± 1 bước giá,
    theo quy chế của sở (vd. ACM 700 đ trên HNX: trần 800 đ chứ không phải 700 đ).
    """
    out = df.copy()
    for col in ("ref", "ceiling", "floor"):
        out[col] = np.nan
    out["at_ceiling"] = pd.array([pd.NA] * len(out), dtype="boolean")
    out["at_floor"] = pd.array([pd.NA] * len(out), dtype="boolean")
    band = np.array([BANDS.get(e, np.nan) if isinstance(e, str) else np.nan for e in exchange])
    if len(out) < 2 or np.isnan(band).all():
        return out

    dates = out["date"].to_numpy()
    prev = out["close"].shift(1).to_numpy(dtype=float)
    ref = _snap(prev, exchange, dates)
    for d, a in acts.items():
        i = np.flatnonzero(dates == d.to_datetime64())
        if len(i) and not np.isnan(prev[i[0]]) and not a["rights_unknown"]:
            j = i[0]
            ref[j] = _snap(np.array([prev[j] * ref_factor(prev[j], a)]), exchange[j : j + 1], dates[j : j + 1])[0]
    gap = out["date"].diff().dt.days.to_numpy()
    same_exchange = np.r_[False, exchange[1:] == exchange[:-1]]
    ok = (
        ~np.isnan(band)
        & same_exchange
        & out["verified"].to_numpy()
        & np.r_[False, out["verified"].to_numpy()[:-1]]
        & (out["date"] >= BAND_SINCE).to_numpy()
        & (np.nan_to_num(gap, nan=1e9) <= HALT_DAYS)
        & ~np.isnan(ref)
    )
    one = limit_tick(ref, exchange, dates)
    ceiling = np.maximum(_floor_tick(ref * (1 + band), exchange, dates), ref + one)
    floor = np.minimum(_ceil_tick(ref * (1 - band), exchange, dates), ref - one)
    close = out["close"].to_numpy(dtype=float)
    out.loc[ok, "ref"] = ref[ok]
    out.loc[ok, "ceiling"] = ceiling[ok]
    out.loc[ok, "floor"] = floor[ok]
    out.loc[ok, "at_ceiling"] = close[ok] >= ceiling[ok] - 0.5
    out.loc[ok, "at_floor"] = close[ok] <= floor[ok] + 0.5
    return out


def outside_band(df: pd.DataFrame) -> pd.DataFrame:
    """Phiên có giá đóng cửa gốc vượt trần/sàn — phải giải thích được (sự kiện quyền thiếu, lỗi nguồn)."""
    m = df["ceiling"].notna() & ((df["close"] > df["ceiling"] + 0.5) | (df["close"] < df["floor"] - 0.5))
    return df.loc[m, ["date", "close", "ref", "ceiling", "floor"]]


# ---------- chạy cho nhiều mã ----------
def exchange_map(client) -> dict[str, str]:
    """{mã: sàn hiện tại} từ danh sách nhóm của Vietcap."""
    out: dict[str, str] = {}
    for ex in ("HOSE", "HNX", "UPCOM"):
        for t in client.group(ex):
            out.setdefault(t, ex)
    return out


@dataclass
class UpdateReport:
    verified: dict[str, float] = field(default_factory=dict)  # mã → tỉ lệ phiên đã kiểm chứng
    unverified_events: dict[str, list[str]] = field(default_factory=dict)
    outside_band: dict[str, int] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)  # chưa có giá

    def summary(self) -> str:
        v = pd.Series(self.verified, dtype=float)
        full = int((v >= 0.99).sum()) if len(v) else 0
        return (
            f"{len(v)} mã, kiểm chứng trung bình {v.mean():.1%} phiên, {full} mã ≥ 99%; "
            f"{len(self.unverified_events)} mã có sự kiện không kiểm chứng được; "
            f"{sum(self.outside_band.values())} phiên vượt biên độ ở {len(self.outside_band)} mã"
            if len(v)
            else "không có mã nào"
        )


def update(
    tickers: Iterable[str],
    *,
    exchanges: dict[str, str] | None = None,
    storage: Storage | None = None,
) -> UpdateReport:
    storage = storage or get_storage()
    exchanges = exchanges or {}
    overrides = load_overrides()
    report = UpdateReport()

    def one(t: str) -> tuple[str, Rebuild | None]:
        key = paths.price_processed(t)
        if not storage.exists(key):
            return t, None
        r = rebuild(storage.read_parquet(key), CA.load(t, storage), exchanges.get(t), overrides.get(t))
        storage.write_parquet(paths.price_unadjusted(t), r.prices)
        return t, r

    with ThreadPoolExecutor(IO_WORKERS) as pool:
        for t, r in pool.map(one, list(dict.fromkeys(tickers))):
            if r is None:
                report.missing.append(t)
                continue
            report.verified[t] = r.verified_share
            bad = [d for d, s, _ in r.events if s in (UNVERIFIED, FEW_ROWS)]
            if bad:
                report.unverified_events[t] = bad
            n_out = len(outside_band(r.prices))
            if n_out:
                report.outside_band[t] = n_out
    return report
