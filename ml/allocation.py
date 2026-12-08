"""Chia tỉ trọng danh mục theo rủi ro — "không bỏ trứng vào một rổ" (/danhmuc phanbo).

Ba cách, từ đơn giản tới có tính tương quan. Không cách nào cần dự báo lợi suất — chỉ dùng độ dao động / tương quan
quá khứ, nên không "dồn hết vào mã được kỳ vọng nhất" như tối ưu Markowitz:
- `equal`        : chia đều 1/N.
- `inverse_vol`  : tỉ trọng ∝ 1 / độ dao động ngày → mã dao động mạnh nhận ít tiền hơn, mỗi mã góp rủi ro gần bằng nhau
                   (nếu bỏ qua tương quan).
- `risk_parity`  : mỗi mã **góp phần rủi ro bằng nhau** vào cả danh mục, có tính tương quan (equal risk contribution):
                   hai mã hay lên xuống cùng nhau bị coi gần như một mã.
Sau đó áp trần: mỗi mã ≤ max(TICKER_CAP, CAP_ROOM / N) — từ 6 mã là 25%, 4 mã 37,5%, 3 mã 50% (trần đúng 1/N sẽ ép
mọi cách chia thành chia đều); mỗi ngành ≤ SECTOR_CAP, tự nới tới mức nhỏ nhất còn thoả được.
Hiệp phương sai ước lượng trên lợi suất ngày COV_WINDOW phiên, co về đường chéo (Ledoit–Wolf) cho ổn định.

So sánh trên dữ liệu Việt Nam: `python -m ml.allocation evaluate` (danh mục ngẫu nhiên, cân lại mỗi tháng, sau phí).
"""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

TICKER_CAP = 0.25
CAP_ROOM = 1.5  # trần mã thực tế ≥ CAP_ROOM / N: chừa chỗ để các cách chia còn khác nhau khi ít mã
SECTOR_CAP = 0.40
COV_WINDOW = 252
MIN_OBS = 120  # cần ≥ chừng này phiên có lợi suất để ước lượng
METHODS = ("equal", "inverse_vol", "risk_parity")


def covariance(returns: pd.DataFrame, window: int = COV_WINDOW) -> pd.DataFrame:
    """Hiệp phương sai lợi suất ngày (Ledoit–Wolf) trên `window` phiên gần nhất; mã thiếu → điền 0 phiên đó."""
    from sklearn.covariance import LedoitWolf

    r = returns.tail(window)
    r = r.loc[:, r.notna().sum() >= min(MIN_OBS, len(r))].fillna(0.0)
    if r.shape[1] == 0:
        return pd.DataFrame()
    cov = LedoitWolf().fit(r.to_numpy()).covariance_
    return pd.DataFrame(cov, index=r.columns, columns=r.columns)


def risk_contributions(w: np.ndarray, cov: np.ndarray) -> np.ndarray:
    """Phần rủi ro (phương sai) mỗi mã góp vào danh mục, tổng = 1."""
    m = cov @ w
    total = float(w @ m)
    return w * m / total if total > 0 else np.full_like(w, 1 / len(w))


def _risk_parity(cov: np.ndarray, tol: float = 1e-10, max_iter: int = 10_000) -> np.ndarray:
    """Tỉ trọng có phần rủi ro bằng nhau (lặp nhân: w ← w·√(mục tiêu / phần góp), chuẩn hoá)."""
    n = cov.shape[0]
    w = 1 / np.sqrt(np.diag(cov))
    w /= w.sum()
    for _ in range(max_iter):
        rc = risk_contributions(w, cov)
        if np.abs(rc - 1 / n).max() < tol:
            break
        w = w * np.sqrt((1 / n) / np.maximum(rc, 1e-18))
        w /= w.sum()
    return w


def raw_weights(method: str, cov: pd.DataFrame) -> pd.Series:
    names = cov.index
    c = cov.to_numpy(float)
    if method == "equal":
        w = np.full(len(names), 1 / len(names))
    elif method == "inverse_vol":
        w = 1 / np.sqrt(np.diag(c))
        w /= w.sum()
    elif method == "risk_parity":
        w = _risk_parity(c)
    else:
        raise ValueError(f"Không có cách chia {method}")
    return pd.Series(w, index=names)


def effective_ticker_cap(n: int, cap: float = TICKER_CAP) -> float:
    """Trần mỗi mã thực tế cho danh mục n mã (1 = không giới hạn)."""
    return min(1.0, max(cap, CAP_ROOM / n)) if n > 0 else 1.0


def _sector_cap(sec: pd.Series, tcap: float, scap: float) -> float:
    """Trần ngành nhỏ nhất ≥ `scap` mà vẫn chia đủ 100% (mỗi ngành chứa tối đa min(số mã × trần mã, trần ngành);
    mã chưa rõ ngành không bị trần ngành)."""
    sizes = sec.dropna().value_counts()
    free = float(sec.isna().sum() * tcap)

    def capacity(c: float) -> float:
        return free + float(np.minimum(sizes * tcap, c).sum())

    if capacity(scap) >= 1 - 1e-12:
        return scap
    lo, hi = scap, 1.0  # capacity tăng theo c → tìm nhị phân
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if capacity(mid) >= 1 - 1e-12 else (mid, hi)
    return hi


def apply_caps(
    w: pd.Series, sectors: dict[str, str | None] | None = None, ticker_cap: float = TICKER_CAP,
    sector_cap: float = SECTOR_CAP,
) -> pd.Series:  # fmt: skip
    """Áp trần mỗi mã / mỗi ngành, giữ tỉ lệ giữa các mã chưa chạm trần.
    - Trần mã thực tế = `effective_ticker_cap(N)`: ≥ CAP_ROOM / N để còn chỗ cho các cách chia khác nhau.
    - Trần ngành tự nới tới mức nhỏ nhất còn thoả được; mã chưa rõ ngành không bị trần ngành."""
    base = w / w.sum()
    tcap = effective_ticker_cap(len(base), ticker_cap)
    sec = pd.Series({t: (sectors or {}).get(t) for t in base.index}, dtype=object)
    scap = _sector_cap(sec, tcap, sector_cap)
    # Tầng 1: chia cho từng nhóm (ngành; mã chưa rõ ngành là nhóm riêng) theo tỉ lệ gốc, trần nhóm =
    # min(trần ngành, số mã × trần mã). Tầng 2: chia trong nhóm theo tỉ lệ gốc, trần mã.
    group = sec.where(sec.notna(), "_" + sec.index.to_series())
    size = group.value_counts()
    gbase = base.groupby(group).sum()
    gcap = pd.Series({g: tcap if g.startswith("_") else min(scap, size[g] * tcap) for g in gbase.index})
    gtotal = _fill(gbase, 1.0, gcap)
    out = pd.Series(0.0, index=base.index)
    for g, tot in gtotal.items():
        members = group[group == g].index
        out[members] = _fill(base[members], float(tot), pd.Series(tcap, index=members))
    return out / out.sum()


def _fill(base: pd.Series, total: float, cap: pd.Series) -> pd.Series:
    """Chia `total` theo tỉ lệ `base`, mỗi phần không vượt `cap`; phần dư dồn cho phần còn chỗ (water-filling)."""
    out = pd.Series(0.0, index=base.index)
    free = pd.Series(True, index=base.index)
    for _ in range(len(base) + 1):
        left = total - float(out[~free].sum())
        b = base[free]
        share = b / b.sum() * left if b.sum() > 0 else pd.Series(left / max(len(b), 1), index=b.index)
        over = share > cap[free] + 1e-12
        if not over.any():
            out[free] = share
            break
        idx = over[over].index
        out[idx] = cap[idx]
        free[idx] = False
    return out


def weights(method: str, returns: pd.DataFrame, sectors: dict[str, str | None] | None = None, **caps) -> pd.Series:
    """Tỉ trọng (tổng 1) cho các mã có đủ lịch sử trong `returns` (bảng lợi suất ngày, phiên × mã)."""
    cov = covariance(returns)
    if cov.empty:
        return pd.Series(dtype=float)
    return apply_caps(raw_weights(method, cov), sectors, **caps)


def portfolio_vol(w: pd.Series, cov: pd.DataFrame) -> float:
    """Độ dao động ngày của danh mục."""
    c = cov.loc[w.index, w.index].to_numpy(float)
    return float(np.sqrt(w.to_numpy() @ c @ w.to_numpy()))


# ---------- so sánh trên dữ liệu Việt Nam ----------
REBALANCE = 21
STUDY_NAMES = 8  # số mã mỗi danh mục ngẫu nhiên (cỡ danh mục người mới hay tự chọn)
STUDY_DRAWS = 200  # số danh mục mỗi năm
STUDY_MIN_VALUE = 5e9
ONE_WAY_COST = 0.003  # TB phí + trượt giá + thuế mỗi chiều (ml/common/backtest.Costs: mua 0,25%, bán 0,35%)


def run_year(
    rets: pd.DataFrame, names: list[str], start: int, end: int, method: str, sectors: dict | None = None,
    rebalance: int = REBALANCE, cost: float = ONE_WAY_COST,
) -> np.ndarray:  # fmt: skip
    """Lợi suất ngày (sau phí) của danh mục `names` từ phiên chỉ số `start` tới `end` (không gồm), cân lại mỗi
    `rebalance` phiên ở giá đóng cửa; tỉ trọng chỉ dùng lợi suất **tới hết** phiên cân lại."""
    r = rets[names].to_numpy(float)
    out = np.zeros(end - start)
    hold = np.zeros(len(names))  # tỉ trọng hiện tại (đã trôi theo giá), tổng = 1 khi đã đầu tư
    for k, t in enumerate(range(start, end)):
        if k % rebalance == 0:  # cân lại ở cuối phiên t-1 (đóng cửa), hưởng lợi suất từ phiên t
            hist = rets.iloc[max(0, t - COV_WINDOW) : t][names]
            w = weights(method, hist, sectors).reindex(names).fillna(0.0).to_numpy()
            if w.sum() == 0:
                w = np.full(len(names), 1 / len(names))
            turnover = np.abs(w - hold).sum() if hold.sum() > 0 else 1.0
            out[k] -= turnover * cost
            hold = w
        day = np.nan_to_num(r[t])
        gross = float(hold @ day)
        out[k] += gross
        hold = hold * (1 + day) / (1 + gross)
    return out


def _stats(daily: np.ndarray) -> dict:
    eq = np.cumprod(1 + daily)
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    start = np.concatenate([[1.0], eq])  # giá trị đầu mỗi phiên
    month = eq[REBALANCE - 1 :] / start[: len(eq) - REBALANCE + 1] - 1 if len(eq) >= REBALANCE else np.array([])
    return {
        "return": float(eq[-1] - 1),
        "vol": float(daily.std() * np.sqrt(252)),
        "max_drawdown": float((eq / peak - 1).min()),
        "worst_month": float(np.min(month)) if len(month) else np.nan,
    }


def evaluate(seed: int = 0, draws: int = STUDY_DRAWS, n_names: int = STUDY_NAMES) -> dict[str, pd.DataFrame]:
    """Mỗi năm: `draws` danh mục ngẫu nhiên `n_names` mã trong nhóm đủ thanh khoản đầu năm; chạy 3 cách chia."""
    from core import tickers as T
    from ml.common import dataset as ds

    panel = ds.load_prices(start="2012-01-01", columns=["close", "value"])
    cal = ds.calendar(panel)
    close = ds.wide(panel, "close", cal)
    rets = (close.ffill() / close.ffill().shift(1) - 1).where(close.ffill().notna())
    liquid = ds.wide(panel, "value", cal).fillna(0).rolling(20, min_periods=20).mean() >= STUDY_MIN_VALUE
    have_hist = rets.notna().rolling(COV_WINDOW, min_periods=1).sum() >= MIN_OBS
    sectors = T.load_sectors()
    rng = np.random.default_rng(seed)
    rows = []
    for year in range(2014, int(cal[-1].year) + 1):
        idx = np.flatnonzero(cal.year == year)
        if len(idx) < REBALANCE * 2:
            continue
        s, e = int(idx[0]), int(idx[-1]) + 1
        pool = [t for t in close.columns if liquid.iloc[s - 1].get(t, False) and have_hist.iloc[s - 1].get(t, False)]
        if len(pool) < n_names * 2:
            continue
        for d in range(draws):
            names = list(rng.choice(pool, n_names, replace=False))
            for m in METHODS:
                st = _stats(run_year(rets, names, s, e, m, sectors))
                rows.append({"year": year, "draw": d, "method": m, **st})
        log.info("Năm %d: %d mã đủ điều kiện, %d danh mục", year, len(pool), draws)
    df = pd.DataFrame(rows)
    base = df[df["method"] == "equal"].set_index(["year", "draw"])
    summary = {}
    for m in METHODS:
        x = df[df["method"] == m].set_index(["year", "draw"])
        summary[m] = {
            "lợi suất năm (trung vị)": x["return"].median(),
            "dao động năm (trung vị)": x["vol"].median(),
            "sụt giảm lớn nhất trong năm (trung vị)": x["max_drawdown"].median(),
            "tháng tệ nhất trong năm (trung vị)": x["worst_month"].median(),
            "sụt ít hơn chia đều (% danh mục)": float((x["max_drawdown"] > base["max_drawdown"] + 1e-12).mean()),
            "lợi suất hơn chia đều (% danh mục)": float((x["return"] > base["return"] + 1e-12).mean()),
        }
    by_year = df.pivot_table(index="year", columns="method", values="max_drawdown", aggfunc="median")[list(METHODS)]
    ret_year = df.pivot_table(index="year", columns="method", values="return", aggfunc="median")[list(METHODS)]
    return {"summary": pd.DataFrame(summary), "drawdown_by_year": by_year, "return_by_year": ret_year, "raw": df}


def main(argv: list[str] | None = None) -> None:
    import argparse
    from datetime import datetime

    from core.calendar import TZ
    from core.log import setup_logging
    from ml.common import research_log
    from ml.research import engine

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["evaluate"])
    ap.add_argument("--draws", type=int, default=STUDY_DRAWS)
    args = ap.parse_args(argv)
    setup_logging(to_file=False)
    res = evaluate(draws=args.draws)
    s = res["summary"]
    pct = set(s.index)
    text = f"""# Chia tỉ trọng theo rủi ro — so sánh trên dữ liệu Việt Nam

Chạy {datetime.now(TZ):%d/%m/%Y %H:%M}. Mỗi năm {args.draws} danh mục ngẫu nhiên {STUDY_NAMES} mã trong nhóm GTGD TB 20
phiên ≥ {STUDY_MIN_VALUE / 1e9:g} tỷ (đầu năm), giữ cả năm, cân lại mỗi {REBALANCE} phiên,
phí {ONE_WAY_COST:.1%} mỗi chiều
trên phần mua bán thêm. Tỉ trọng chỉ dùng lợi suất tới phiên cân lại; trần {TICKER_CAP:.0%} mỗi mã, {SECTOR_CAP:.0%}
mỗi ngành. Không xét T+2, trần/sàn (như nhau cho cả ba cách — đây là so sánh giữa các cách chia, không phải lợi suất
thực tế đạt được).

## Tổng hợp (mọi năm × mọi danh mục)

{engine._table(s.T, pct=pct, index_name="cách chia")}

## Sụt giảm lớn nhất trong năm — trung vị theo năm

{engine._table(res["drawdown_by_year"], pct=set(METHODS), index_name="năm")}

## Lợi suất năm — trung vị theo năm

{engine._table(res["return_by_year"], pct=set(METHODS), index_name="năm")}
"""
    research_log.log_run(
        "study", "allocation", params={"draws": args.draws, "names": STUDY_NAMES, "rebalance": REBALANCE},
        metrics={f"{m}:{k}": float(v) for m in s.columns for k, v in s[m].items()},
    )  # fmt: skip
    key = research_log.write_report("allocation", text)
    with pd.option_context("display.width", 200, "display.float_format", "{:.4f}".format):
        log.info("%s\n→ %s", s, key)


if __name__ == "__main__":
    main()
