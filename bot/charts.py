"""Vẽ biểu đồ nến thành ảnh PNG (bytes) để gửi qua Telegram."""

from __future__ import annotations

import io

import matplotlib

matplotlib.use("Agg")  # không cần màn hình; phải đặt trước khi import pyplot/mplfinance

import matplotlib.pyplot as plt  # noqa: E402
import mplfinance as mpf  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402

UP, DOWN, MA = "#16a34a", "#dc2626", "#2563eb"

_STYLE = mpf.make_mpf_style(
    base_mpf_style="charles",
    marketcolors=mpf.make_marketcolors(up=UP, down=DOWN, edge="inherit", wick="inherit", volume="inherit"),
    mavcolors=[MA],
    gridstyle=":",
    y_on_right=True,
    rc={"font.size": 9},
)


def _thousands(v: float, _pos: int) -> str:
    return f"{v:,.0f}".replace(",", ".")


def _millions(v: float, _pos: int) -> str:
    return f"{v / 1e6:,.0f}tr".replace(",", ".") if v >= 1e6 else _thousands(v, _pos)


def candles(df: pd.DataFrame, title: str, sessions: int = 66) -> bytes:
    """Nến ngày cho `sessions` phiên gần nhất (≈3 tháng), kèm khối lượng và đường TB 20 phiên.

    Đường TB tính trên toàn bộ dữ liệu rồi mới cắt, để có giá trị ngay từ nến đầu tiên.
    """
    full = df.set_index("date")[["open", "high", "low", "close", "volume"]]
    ma20 = full["close"].rolling(20).mean().tail(sessions)
    data = full.tail(sessions)
    data.columns = ["Open", "High", "Low", "Close", "Volume"]

    fig, axes = mpf.plot(
        data,
        type="candle",
        style=_STYLE,
        volume=True,
        addplot=[mpf.make_addplot(ma20, color=MA, width=1.2)] if ma20.notna().any() else [],
        ylabel="",
        ylabel_lower="",
        figsize=(8, 5),
        panel_ratios=(3, 1),
        datetime_format="%d/%m",
        xrotation=0,
        returnfig=True,
    )
    axes[0].yaxis.set_major_formatter(FuncFormatter(_thousands))
    axes[2].yaxis.set_major_formatter(FuncFormatter(_millions))
    for ax in axes:  # mplfinance tự ghi "10^6" vào nhãn trục khối lượng — bỏ đi
        ax.set_ylabel("")
        ax.yaxis.get_offset_text().set_visible(False)
    for bar in axes[2].patches:  # bỏ viền mặc định của cột khối lượng
        bar.set_edgecolor(bar.get_facecolor())
    fig.suptitle(title, fontsize=12, fontweight="bold", x=0.02, ha="left")
    axes[0].text(0.01, 0.97, "— TB 20 phiên", color=MA, transform=axes[0].transAxes, va="top", fontsize=8)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=110, bbox_inches="tight")
    plt.close(fig)
    return buf.getvalue()
