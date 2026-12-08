"""Danh mục mô phỏng sau phí, ràng buộc T+2 (ARCHITECTURE §9.1, §9.5).

    bt = simulate(scores, prices, top_n=10, rebalance_every=5)
    bt.summary()      # lợi suất năm, Sharpe, sụt giảm lớn nhất, vòng quay, tổng phí
    bt.by_year()      # kết quả từng năm (2018, 2020, 2022…)

Đầu vào (bảng dọc):
- `scores`: `date, ticker, score` — điểm tính xong **sau phiên** `date`, điểm cao = muốn nắm giữ.
- `prices`: `date, ticker, adj_close`, tuỳ chọn `value` (GTGD, đồng) để lọc thanh khoản,
  `can_buy` / `can_sell` (vd. False khi trắng bên bán ở giá trần / trắng bên mua ở giá sàn).

Quy tắc (thận trọng, nghiêng về đánh giá thấp):
- Điểm ngày s → khớp lệnh ở giá đóng cửa phiên s + `lag` (mặc định 1): không giao dịch bằng giá đã dùng để tính điểm.
- Cân lại mỗi `rebalance_every` phiên: `top_n` mã điểm cao nhất, tỉ trọng bằng nhau; thiếu mã → để tiền mặt.
- T+2: mã mua ở phiên i chỉ bán được từ phiên i + `settlement`; mã chưa bán được thì giữ nguyên.
- Lọc thanh khoản: GTGD trung bình 20 phiên tới phiên s ≥ `min_value`.
- Mã mất giá liên tục `stale_exit` phiên (ngừng giao dịch, huỷ niêm yết) → coi như bán ở giá cuối, có phí.
- Phí mỗi chiều = môi giới + trượt giá; bán thêm thuế 0,1%.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

YEAR = 252


@dataclass(frozen=True)
class Costs:
    commission: float = 0.0015  # môi giới mỗi chiều (0,15–0,25%)
    sell_tax: float = 0.001  # thuế bán 0,1%
    slippage: float = 0.001  # trượt giá mỗi chiều

    @property
    def buy(self) -> float:
        return self.commission + self.slippage

    @property
    def sell(self) -> float:
        return self.commission + self.slippage + self.sell_tax


DEFAULT_COSTS = Costs()
NO_COSTS = Costs(0.0, 0.0, 0.0)


def _max_drawdown(equity: pd.Series) -> float:
    """Tính từ vốn ban đầu (1,0): phí mua phiên đầu cũng là sụt giảm."""
    if not len(equity):
        return float("nan")
    eq = np.r_[1.0, equity.to_numpy()]
    return float((eq / np.maximum.accumulate(eq) - 1).min())


def _stats(net: pd.Series, turnover: pd.Series, cost: pd.Series) -> dict:
    n = len(net)
    if n == 0:
        return {}
    equity = (1 + net).cumprod()
    total = float(equity.iloc[-1] - 1)
    years = n / YEAR
    sd = float(net.std())
    return {
        "sessions": n,
        "total_return": total,
        "annual_return": float((1 + total) ** (1 / years) - 1) if total > -1 else -1.0,
        "annual_vol": sd * math.sqrt(YEAR),
        "sharpe": float(net.mean() / sd * math.sqrt(YEAR)) if sd > 0 else float("nan"),
        "max_drawdown": _max_drawdown(equity),
        "annual_turnover": float(turnover.sum() / years),
        "total_cost": float(cost.sum()),
    }


@dataclass
class Backtest:
    daily: pd.DataFrame  # date, gross, cost, net, equity, turnover, positions, cash
    trades: pd.DataFrame = field(default_factory=pd.DataFrame)  # date, ticker, side, weight

    def summary(self) -> dict:
        d = self.daily
        out = _stats(d["net"], d["turnover"], d["cost"])
        if out:
            out["avg_positions"] = float(d["positions"].mean())
        return out

    def by_year(self) -> pd.DataFrame:
        d = self.daily
        rows = {y: _stats(g["net"], g["turnover"], g["cost"]) for y, g in d.groupby(pd.to_datetime(d["date"]).dt.year)}
        return pd.DataFrame.from_dict(rows, orient="index").rename_axis("year")


def simulate(
    scores: pd.DataFrame,
    prices: pd.DataFrame,
    *,
    top_n: int = 10,
    rebalance_every: int = 5,
    costs: Costs = DEFAULT_COSTS,
    lag: int = 1,
    settlement: int = 2,
    min_value: float | None = None,
    stale_exit: int = 20,
) -> Backtest:
    if lag < 1:
        raise ValueError("lag phải ≥ 1: không khớp lệnh bằng chính giá đã dùng để tính điểm")
    px = prices.assign(date=pd.to_datetime(prices["date"]).dt.normalize())
    close = px.pivot(index="date", columns="ticker", values="adj_close").sort_index().astype(float)
    cal, tickers = close.index, close.columns
    rets = (close / close.ffill().shift(1) - 1).to_numpy()  # lợi suất so với giá gần nhất trước đó
    have = close.notna().to_numpy()

    def _flag(col: str) -> np.ndarray:
        if col not in px:
            return np.ones(close.shape, dtype=bool)
        f = px.pivot(index="date", columns="ticker", values=col).reindex(index=cal, columns=tickers)
        return f.astype("boolean").fillna(True).to_numpy(dtype=bool)

    can_buy, can_sell = _flag("can_buy") & have, _flag("can_sell") & have
    if min_value is not None and "value" in px:
        val = px.pivot(index="date", columns="ticker", values="value").reindex(index=cal, columns=tickers)
        liquid = (val.rolling(20, min_periods=10).mean() >= min_value).to_numpy()
    else:
        liquid = np.ones(close.shape, dtype=bool)

    sc = scores.assign(date=pd.to_datetime(scores["date"]).dt.normalize())
    score = sc.pivot(index="date", columns="ticker", values="score").reindex(index=cal, columns=tickers).to_numpy()
    signal_days = np.flatnonzero(~np.isnan(score).all(axis=1))
    if not len(signal_days):
        raise ValueError("Không có điểm nào trùng lịch giá")
    first = signal_days[0]
    exec_days = {s + lag: s for s in range(first, len(cal) - lag, rebalance_every)}

    k = len(tickers)
    w = np.zeros(k)  # tỉ trọng theo giá trị danh mục, phần còn lại là tiền mặt
    bought_at = np.full(k, -(10**9))
    stale = np.zeros(k, dtype=int)
    rows, trades = [], []
    for i in range(first + 1, len(cal)):
        r = np.nan_to_num(rets[i])
        gross = float(w @ r)
        w = w * (1 + r) / (1 + gross) if gross > -1 else np.zeros(k)
        stale = np.where(have[i], 0, stale + 1)
        cost = turnover = 0.0
        dw = np.zeros(k)

        out = (w > 0) & (stale >= stale_exit)  # mất giá quá lâu → bán ở giá cuối
        dw[out] = -w[out]

        if i in exec_days:
            s = exec_days[i]
            ok = ~np.isnan(score[s]) & liquid[s] & have[i]
            cand = np.flatnonzero(ok)
            target = cand[np.argsort(-score[s][cand], kind="stable")[:top_n]]
            sellable = can_sell[i] & (i - bought_at >= settlement)
            held = w + dw > 0
            locked = held & ~np.isin(np.arange(k), target) & ~sellable
            free = 1 - float((w + dw)[locked].sum())
            desired = np.zeros(k)
            if len(target):
                desired[target] = free / len(target)
            desired[locked] = (w + dw)[locked]
            new = w + dw
            want = desired - new
            buy = (want > 1e-12) & can_buy[i]
            sell = (want < -1e-12) & sellable
            dw = dw + np.where(buy | sell, want, 0.0)
            excess = float((w + dw).sum()) - 1  # mã trong target chưa bán bớt được (T+2) → mua ít lại
            if excess > 1e-12:
                b = np.clip(dw, 0, None) * buy
                dw = dw - b * min(1.0, excess / b.sum()) if b.sum() > 0 else dw

        if dw.any():
            buys, sells = np.clip(dw, 0, None), np.clip(-dw, 0, None)
            cost = float(buys.sum() * costs.buy + sells.sum() * costs.sell)
            turnover = float(np.abs(dw).sum() / 2)
            w = np.clip(w + dw, 0, None)
            bought_at = np.where(buys > 0, i, bought_at)
            for j in np.flatnonzero(dw):
                trades.append((cal[i], tickers[j], "buy" if dw[j] > 0 else "sell", float(abs(dw[j]))))

        net = (1 + gross) * (1 - cost) - 1
        rows.append((cal[i], gross, cost, net, turnover, int((w > 1e-12).sum()), float(1 - w.sum())))

    daily = pd.DataFrame(rows, columns=["date", "gross", "cost", "net", "turnover", "positions", "cash"])
    daily.insert(4, "equity", (1 + daily["net"]).cumprod())
    return Backtest(daily, pd.DataFrame(trades, columns=["date", "ticker", "side", "weight"]))
