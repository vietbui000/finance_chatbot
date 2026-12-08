"""Bộ máy kiểm chứng một yếu tố (ARCHITECTURE §9.2).

Quy trình cho mỗi yếu tố:
1. Giả thuyết và chiều kỳ vọng được viết **trong code trước khi chạy** (`Factor.hypothesis`, `direction`).
   Không sửa giả thuyết, tham số hay chiều sau khi đã thấy kết quả — muốn thử biến thể thì tạo yếu tố mới
   (nhật ký đếm số lần thử).
2. Mỗi `horizon` phiên (mặc định 21 ≈ 1 tháng, không chồng lấn) chia các mã đủ thanh khoản thành `n_groups` nhóm.
3. Đo IC Spearman, lợi suất từng nhóm, chênh lệch nhóm cao − thấp, theo từng năm và hai nửa giai đoạn.
4. Danh mục mô phỏng: top 10 theo yếu tố, sau phí + T+2, so với danh mục chia đều mọi mã đủ thanh khoản.
5. Chỉ dùng dữ liệu **trước holdout** (6 tháng cuối khoá lại, `ml.common.validation`).
6. Ghi nhật ký (`research_log`) và báo cáo `reports/research/{yếu tố}/{ngày}.md`.

Tiêu chí đạt (cố định trước, mọi điều kiện đều phải thoả):
- IC trung bình cùng chiều giả thuyết, t ≥ 2 (kỳ không chồng lấn);
- chênh lệch nhóm cao − thấp dương ở ≥ 60% số năm;
- chênh lệch dương ở cả hai nửa giai đoạn;
- danh mục top 10 sau phí có lợi suất năm cao hơn danh mục chia đều.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np
import pandas as pd

from core import paths
from core.calendar import TZ
from core.storage import get_storage
from ml.common import dataset as ds
from ml.common import metrics, research_log
from ml.common.backtest import simulate
from ml.common.validation import holdout_start

log = logging.getLogger(__name__)

RESEARCH_START = "2013-01-01"  # cần ≥ 1 năm lịch sử trước đó cho yếu tố 12 tháng
HISTORY_YEARS = 2  # nạp thêm chừng này năm trước RESEARCH_START để tính yếu tố
GATE_T = 2.0
GATE_YEARS = 0.6


@dataclass(frozen=True)
class Factor:
    name: str
    group: str  # đà giá, rủi ro, thanh khoản…
    hypothesis: str
    direction: int  # +1: điểm cao → kỳ vọng lợi suất cao; −1: ngược lại
    compute: Callable[[Ctx], pd.DataFrame]  # bảng phiên × mã
    start: str | None = None  # đầu giai đoạn nghiên cứu nếu khác RESEARCH_START (vd. BCTC chỉ có từ 2018)

    def __post_init__(self) -> None:
        if self.direction not in (1, -1):
            raise ValueError("direction phải là 1 hoặc -1")
        if len(self.hypothesis.strip()) < 20:
            raise ValueError(f"{self.name}: cần viết giả thuyết trước khi chạy")


@dataclass
class Ctx:
    """Dữ liệu dạng rộng (phiên × mã) dùng chung cho mọi yếu tố."""

    panel: pd.DataFrame
    cal: pd.DatetimeIndex
    close: pd.DataFrame  # NaN ở phiên không giao dịch
    value: pd.DataFrame  # 0 ở phiên không giao dịch
    index_close: pd.Series
    fund: pd.DataFrame | None = None  # BCTC quý theo thời điểm công bố (ml/research/fundamentals.py)
    sectors: dict[str, str] | None = None
    _cache: dict = field(default_factory=dict, repr=False)

    @classmethod
    def from_panel(
        cls,
        panel: pd.DataFrame,
        index_close: pd.Series,
        cal: pd.DatetimeIndex | None = None,
        fund: pd.DataFrame | None = None,
        sectors: dict[str, str] | None = None,
    ) -> Ctx:
        cal = ds.calendar(panel) if cal is None else cal
        return cls(
            panel=panel,
            cal=cal,
            close=ds.wide(panel, "close", cal),
            value=ds.wide(panel, "value", cal).fillna(0.0),
            index_close=index_close.reindex(cal).ffill(),
            fund=fund,
            sectors=sectors,
        )

    @classmethod
    def load(cls, start: str = RESEARCH_START) -> Ctx:
        first = pd.Timestamp(start) - pd.DateOffset(years=HISTORY_YEARS)
        panel = ds.load_prices(start=first, columns=["close", "value", "at_ceiling", "at_floor"])
        idx = get_storage().read_parquet(paths.index_processed(ds.INDEX), columns=["date", "close"])
        idx_close = pd.Series(idx["close"].to_numpy(float), index=pd.to_datetime(idx["date"]).dt.tz_localize(None))
        st = get_storage()
        fund = st.read_parquet(paths.FUNDAMENTAL_PIT) if st.exists(paths.FUNDAMENTAL_PIT) else None
        from core import tickers

        return cls.from_panel(panel, idx_close.sort_index(), ds.calendar(panel), fund, tickers.load_sectors())

    @property
    def px(self) -> pd.DataFrame:
        """Giá dùng tính toán: giá gần nhất, tối đa FFILL_LIMIT phiên."""
        if "px" not in self._cache:
            self._cache["px"] = self.close.ffill(limit=ds.FFILL_LIMIT)
        return self._cache["px"]

    @property
    def ret(self) -> pd.DataFrame:
        """Lợi suất ngày (NaN nếu không giao dịch)."""
        if "ret" not in self._cache:
            self._cache["ret"] = (self.close / self.px.shift(1) - 1).where(self.close.notna())
        return self._cache["ret"]

    def fundamental(self, col: str) -> pd.DataFrame:
        """Giá trị BCTC `col` của quý mới nhất đã công bố tại mỗi phiên (phiên × mã)."""
        if self.fund is None:
            raise RuntimeError("Chưa có BCTC theo thời điểm — chạy `python -m ml.research.fundamentals`")
        key = f"fund:{col}"
        if key not in self._cache:
            from ml.research.fundamentals import asof_wide

            self._cache[key] = asof_wide(self.fund, col, self.cal, self.close.columns)
        return self._cache[key]

    @property
    def mcap(self) -> pd.DataFrame:
        """Vốn hoá mỗi phiên = vốn hoá cuối kỳ gần nhất đã biết × biến động giá điều chỉnh từ cuối kỳ."""
        if "mcap" not in self._cache:
            m = self.fundamental("mcap_pe") * self.px / self.fundamental("adj_pe")
            self._cache["mcap"] = m.where(m > 0)
        return self._cache["mcap"]

    def sector_relative(self, w: pd.DataFrame) -> pd.DataFrame:
        """Trừ trung vị ngành mỗi phiên (ngành < 3 mã có giá trị → NaN); mã không rõ ngành → NaN."""
        sec = pd.Series({t: (self.sectors or {}).get(t) for t in w.columns})
        out = pd.DataFrame(np.nan, index=w.index, columns=w.columns)
        for _s, cols in sec.dropna().groupby(sec.dropna()).groups.items():
            part = w[list(cols)]
            med = part.median(axis=1).where(part.notna().sum(axis=1) >= 3)
            out[list(cols)] = part.sub(med, axis=0)
        return out

    def forward(self, horizon: int) -> pd.DataFrame:
        key = f"fwd{horizon}"
        if key not in self._cache:
            target = self.close.ffill(limit=max(ds.FFILL_LIMIT, horizon)).shift(-horizon)
            self._cache[key] = target / self.px - 1
        return self._cache[key]

    def liquid(self, min_value: float, window: int = 20) -> pd.DataFrame:
        return self.value.rolling(window, min_periods=window).mean() >= min_value


@dataclass
class Result:
    factor: Factor
    samples: pd.DataFrame  # date, ticker, score, fwd
    ic: pd.Series
    quantiles: pd.DataFrame
    universe: pd.Series  # lợi suất trung bình mọi mã đủ thanh khoản, theo kỳ
    by_year: pd.DataFrame
    halves: pd.DataFrame
    portfolio: dict
    benchmark: dict
    portfolio_years: pd.DataFrame
    gates: dict[str, bool]
    params: dict

    @property
    def passed(self) -> bool:
        return all(self.gates.values())

    def metrics(self) -> dict:
        s = metrics.ic_summary(self.ic)
        spread = self.quantiles.iloc[:, -1] - self.quantiles.iloc[:, 0]
        return {
            "ic_mean": s["mean"],
            "ic_t": s["t"],
            "ic_positive": s["positive"],
            "periods": s["n"],
            "spread_mean": float(spread.mean()),
            "spread_years_positive": float((self.by_year["spread"] > 0).mean()),
            "top10_annual": self.portfolio.get("annual_return"),
            "benchmark_annual": self.benchmark.get("annual_return"),
            "top10_sharpe": self.portfolio.get("sharpe"),
            "passed": self.passed,
            **{f"gate_{k}": v for k, v in self.gates.items()},
        }


def rebalance_dates(cal: pd.DatetimeIndex, start, end, horizon: int) -> pd.DatetimeIndex:
    """Mốc chia nhóm cách nhau `horizon` phiên; nhãn của mốc cuối phải biết trước `end`."""
    i0 = int(cal.searchsorted(pd.Timestamp(start)))
    i_end = int(cal.searchsorted(pd.Timestamp(end)))  # phiên đầu tiên ≥ end
    idx = np.arange(i0, len(cal), horizon)
    return cal[idx[idx + horizon < i_end]]


def run_factor(
    f: Factor,
    ctx: Ctx,
    *,
    horizon: int = 21,
    n_groups: int = 5,
    min_value: float = 5e9,
    min_names: int = 30,
    top_n: int = 10,
    start: str | None = None,
    end=None,
) -> Result:
    start = start or f.start or RESEARCH_START
    end = holdout_start(ctx.cal) if end is None else pd.Timestamp(end)
    score = f.compute(ctx).reindex(index=ctx.cal, columns=ctx.close.columns) * f.direction
    liquid = ctx.liquid(min_value)
    fwd = ctx.forward(horizon)
    traded = ctx.close.notna()  # chỉ xếp hạng mã có giao dịch ở phiên chia nhóm
    dates = rebalance_dates(ctx.cal, start, end, horizon)

    ok = (liquid & traded & score.notna() & fwd.notna()).loc[dates]
    s = score.loc[dates].where(ok).stack().rename("score")
    r = fwd.loc[dates].where(ok).stack().rename("fwd")
    samples = pd.concat([s, r], axis=1).dropna().rename_axis(["date", "ticker"]).reset_index()
    counts = samples.groupby("date").size()
    samples = samples[samples["date"].isin(counts[counts >= min_names].index)]

    ic = metrics.ic_series(samples, "score", "fwd", min_names=min_names)
    q = metrics.quantile_returns(samples, "score", "fwd", n=n_groups, min_names=min_names)
    universe = samples.groupby("date")["fwd"].mean()
    spread = q[n_groups] - q[1]

    year = pd.Index(pd.to_datetime(q.index).year, name="year")
    by_year = pd.DataFrame(
        {
            "ic": ic.groupby(pd.to_datetime(ic.index).year).mean(),
            "spread": spread.groupby(year).mean(),
            "top_excess": (q[n_groups] - universe.reindex(q.index)).groupby(year).mean(),
            "names": (
                samples.groupby(pd.to_datetime(samples["date"]).dt.year).size()
                / samples.groupby(pd.to_datetime(samples["date"]).dt.year)["date"].nunique()
            )
            .round()
            .astype(int),
        }
    )
    mid = len(q) // 2
    halves = pd.DataFrame(
        {
            "from": [q.index[0], q.index[mid]] if len(q) > 1 else [],
            "ic": [ic.iloc[:mid].mean(), ic.iloc[mid:].mean()] if len(q) > 1 else [],
            "spread": [spread.iloc[:mid].mean(), spread.iloc[mid:].mean()] if len(q) > 1 else [],
        }
    )

    # Danh mục mô phỏng: top N theo yếu tố vs chia đều mọi mã đủ thanh khoản — cùng phí, cùng quy tắc.
    window = ctx.panel[(ctx.panel["date"] >= pd.Timestamp(start)) & (ctx.panel["date"] < end)]
    prices = pd.concat([window, ds.tradable(window)], axis=1).rename(columns={"close": "adj_close"})
    sim_scores = samples[["date", "ticker", "score"]]
    kw = {"rebalance_every": horizon, "min_value": min_value}
    port = simulate(sim_scores, prices, top_n=top_n, **kw)
    bench = simulate(sim_scores.assign(score=1.0), prices, top_n=10_000, **kw)
    portfolio, benchmark = port.summary(), bench.summary()
    py = pd.DataFrame({"top": port.by_year()["total_return"], "equal_weight": bench.by_year()["total_return"]})

    s_ic = metrics.ic_summary(ic)
    gates = {
        "ic": bool(s_ic["mean"] > 0 and s_ic["t"] >= GATE_T),
        "years": bool((by_year["spread"].dropna() > 0).mean() >= GATE_YEARS) if len(by_year) else False,
        "halves": bool(len(halves) == 2 and (halves["spread"] > 0).all()),
        "portfolio": bool(portfolio.get("annual_return", -1) > benchmark.get("annual_return", 0)),
    }
    params = {
        "horizon": horizon,
        "n_groups": n_groups,
        "min_value": min_value,
        "min_names": min_names,
        "top_n": top_n,
        "start": str(pd.Timestamp(start).date()),
        "end": str(end.date()),
        "direction": f.direction,
    }
    return Result(f, samples, ic, q, universe, by_year, halves, portfolio, benchmark, py, gates, params)


# ---------- báo cáo ----------
def _fmt(v, pct: bool = False, nd: int = 3) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "—"
    if isinstance(v, (bool, np.bool_)):
        return "✅" if v else "❌"
    if isinstance(v, str):
        return v
    if pct:
        return f"{v * 100:+.2f}%".replace(".", ",")
    if isinstance(v, (int, np.integer)):
        return f"{v:,}".replace(",", ".")
    return f"{v:.{nd}f}".replace(".", ",")


def _table(df: pd.DataFrame, pct: set[str] = frozenset(), index_name: str = "") -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join([index_name, *map(str, cols)]) + " |", "|" + "---|" * (len(cols) + 1)]
    for k, i in enumerate(df.index):  # đọc theo cột để giữ kiểu (iterrows ép cả dòng về float)
        lines.append("| " + " | ".join([str(i), *(_fmt(df[c].iloc[k], c in pct) for c in cols)]) + " |")
    return "\n".join(lines)


def report(res: Result, trials: int) -> str:
    f, m, p = res.factor, res.metrics(), res.params
    verdict = "**ĐẠT**" if res.passed else "**KHÔNG ĐẠT**"
    q = res.quantiles.mean().to_frame("lợi suất TB/kỳ").T
    gate_names = {
        "ic": f"IC trung bình > 0, t ≥ {GATE_T:g}",
        "years": f"chênh lệch dương ở ≥ {GATE_YEARS:.0%} số năm",
        "halves": "chênh lệch dương ở cả hai nửa giai đoạn",
        "portfolio": f"top {p['top_n']} sau phí hơn danh mục chia đều",
    }
    halves = res.halves.assign(**{"from": res.halves["from"].astype(str)}).set_index("from")
    per_period = res.samples.groupby("date").size().mean()
    sharpe = _fmt(m["top10_sharpe"], nd=2)
    return f"""# Yếu tố `{f.name}` — {verdict}

Nhóm: {f.group} · chạy {datetime.now(TZ):%d/%m/%Y %H:%M} · lần thử thứ {trials} của yếu tố này

**Giả thuyết (viết trước khi chạy):** {f.hypothesis}
Chiều kỳ vọng: {"điểm cao → lợi suất cao" if f.direction > 0 else "điểm thấp → lợi suất cao (đã đảo dấu)"}.

Dữ liệu: {p["start"]} → trước {p["end"]} (holdout khoá), kỳ {p["horizon"]} phiên không chồng lấn, mã có GTGD TB 20 phiên
≥ {p["min_value"] / 1e9:g} tỷ, ≥ {p["min_names"]} mã/kỳ; {m["periods"]} kỳ, trung bình {per_period:.0f} mã/kỳ.

## Kết luận

| Tiêu chí | Kết quả |
|---|---|
{chr(10).join(f"| {gate_names[k]} | {_fmt(v)} |" for k, v in res.gates.items())}

## Chỉ số chính

| Chỉ số | Giá trị |
|---|---|
| IC trung bình | {_fmt(m["ic_mean"])} (t = {_fmt(m["ic_t"], nd=2)}, kỳ dương {_fmt(m["ic_positive"], pct=True)}) |
| Chênh lệch nhóm {p["n_groups"]} − nhóm 1 / kỳ | {_fmt(m["spread_mean"], pct=True)} |
| Top {p["top_n"]} sau phí, lợi suất năm | {_fmt(m["top10_annual"], pct=True)} (Sharpe {sharpe}) |
| Chia đều mọi mã đủ thanh khoản, lợi suất năm | {_fmt(m["benchmark_annual"], pct=True)} |
| Sụt giảm lớn nhất top {p["top_n"]} | {_fmt(res.portfolio.get("max_drawdown"), pct=True)} |
| Vòng quay năm top {p["top_n"]} | {_fmt(res.portfolio.get("annual_turnover"), nd=1)} |

{metrics.too_good("ic", m["ic_mean"]) or ""}

## Lợi suất theo nhóm (1 = thấp nhất … {p["n_groups"]} = cao nhất theo hướng giả thuyết)

{_table(q, pct=set(q.columns))}

## Theo năm

{_table(res.by_year, pct={"spread", "top_excess"}, index_name="năm")}

## Hai nửa giai đoạn

{_table(halves, pct={"spread"}, index_name="từ")}

## Danh mục mô phỏng theo năm (sau phí)

{_table(res.portfolio_years, pct={"top", "equal_weight"}, index_name="năm")}
"""


def study(f: Factor, ctx: Ctx, **kw) -> Result:
    """Chạy, ghi nhật ký và báo cáo."""
    res = run_factor(f, ctx, **kw)
    research_log.log_run("factor", f.name, params=res.params, metrics=res.metrics(), notes=f.hypothesis)
    key = research_log.write_report(f.name, report(res, research_log.trial_count(f.name, kind="factor")))
    log.info(
        "%s: %s — IC %.3f (t %.1f), top %s %.1f%%/năm vs chia đều %.1f%% → %s",
        f.name,
        "ĐẠT" if res.passed else "không đạt",
        res.metrics()["ic_mean"],
        res.metrics()["ic_t"],
        res.params["top_n"],
        (res.portfolio.get("annual_return") or float("nan")) * 100,
        (res.benchmark.get("annual_return") or float("nan")) * 100,
        key,
    )
    return res
