"""Danh sách task cuối ngày (ARCHITECTURE §5.2).

Mỗi task là một lệnh `python -m <module> <args>` chạy trong tiến trình con.

Chạy tiến trình con cho mọi task (không chỉ task nặng): lỗi hay tràn bộ nhớ của pipeline không kéo bot chết theo,
và mỗi task chạy tay được y hệt (`python -m jobs.run <task>`).

Lịch (`days`):
- `trading`: ngày giao dịch (core/calendar), lúc `at`;
- `daily`: mọi ngày;
- `mon` … `sun`: mỗi tuần một lần.

`run_date` của một lần chạy = ngày của lần chạy theo lịch
(vd. giá phiên thứ Hai chạy bù sáng thứ Ba vẫn là run_date thứ Hai).
`after`: chỉ chạy khi các task này đã `done` cho cùng run_date (phải cùng lịch `days`).

Task của giai đoạn sau (khối ngoại, dự báo, event study…) thêm vào đây khi có pipeline.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, time, timedelta

EXCHANGES = ("HOSE", "HNX", "UPCOM")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAYS = ("trading", "daily", *WEEKDAYS)

Args = tuple[str, ...] | Callable[[date], tuple[str, ...]]


@dataclass(frozen=True)
class Task:
    name: str
    module: str
    at: time
    days: str = "trading"
    args: Args = ()
    after: tuple[str, ...] = ()
    timeout: timedelta = timedelta(hours=1)
    description: str = ""
    weekly: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        if self.days not in DAYS:
            raise ValueError(f"{self.name}: days={self.days!r} không hợp lệ")
        object.__setattr__(self, "weekly", self.days in WEEKDAYS)

    def argv(self, run_date: date) -> list[str]:
        args = self.args(run_date) if callable(self.args) else self.args
        return ["-m", self.module, *args]


def _news_pdf_args(run_date: date) -> tuple[str, ...]:
    # Chỉ tin mới (7 ngày): tồn đọng lịch sử chạy tay theo đợt (`python -m pipelines.news_pdf run`)
    return ("run", "--since", (run_date - timedelta(days=7)).isoformat())


def _market_summary_args(run_date: date) -> tuple[str, ...]:
    return ("market_summary", "--date", run_date.isoformat())


TASKS: tuple[Task, ...] = (
    # ---- Ngày giao dịch ----
    Task(
        "update_prices",
        "pipelines.prices",
        time(15, 30),
        args=("--group", *EXCHANGES),
        timeout=timedelta(hours=1),
        description="Giá EOD toàn thị trường",
    ),
    Task("update_indices", "pipelines.indices", time(15, 30), timeout=timedelta(minutes=15), description="Chỉ số"),
    Task(
        "rebuild_unadjusted",
        "pipelines.corporate_actions",
        time(15, 30),
        args=("--group", *EXCHANGES, "--rebuild-only"),
        after=("update_prices",),
        timeout=timedelta(hours=1),
        description="Dựng lại giá gốc + trần/sàn từ giá mới",
    ),
    Task(
        "build_market",
        "features.market",
        time(15, 30),
        after=("update_prices", "update_indices"),
        timeout=timedelta(minutes=30),
        description="Ảnh chụp thị trường: trạng thái, độ rộng, xếp hạng mã và ngành (cho /tongquan)",
    ),
    Task(
        "build_panel",
        "ml.common.dataset",
        time(15, 30),
        after=("update_prices", "rebuild_unadjusted"),
        timeout=timedelta(minutes=30),
        description="Gộp giá mọi mã thành một bảng cho nghiên cứu/model (processed/panel/prices.parquet)",
    ),
    Task(
        "send_market_summary",
        "bot.broadcast",
        time(17, 15),
        args=_market_summary_args,
        after=("build_market",),
        timeout=timedelta(minutes=30),
        description="Gửi tóm tắt /thitruong cho người đăng ký (bỏ qua nếu chạy bù sang ngày khác)",
    ),
    Task(
        "update_news",
        "pipelines.news",
        time(16, 0),
        args=("update", "--group", *EXCHANGES),
        timeout=timedelta(hours=1),
        description="Tin SSI (tải lại 7 ngày gần nhất để bù tin đăng muộn)",
    ),
    Task(
        "extract_news_pdf",
        "pipelines.news_pdf",
        time(16, 15),
        args=_news_pdf_args,
        after=("update_news",),
        timeout=timedelta(hours=3),
        description="Tải + OCR PDF tin quan trọng 7 ngày gần nhất",
    ),
    # ---- Hằng ngày ----
    Task(
        "backup",
        "jobs.backup",
        time(23, 0),
        days="daily",
        timeout=timedelta(hours=1),
        description="Sao lưu app.db + bản sao dữ liệu không tải lại được về máy",
    ),
    # ---- Hằng tuần ----
    Task(
        "update_symbols",
        "pipelines.symbols",
        time(2, 0),
        days="sat",
        timeout=timedelta(minutes=15),
        description="Danh mục mã (kể cả mã huỷ niêm yết)",
    ),
    Task(
        "update_financials",
        "pipelines.financials",
        time(2, 0),
        days="sat",
        args=("--group", *EXCHANGES),
        after=("update_symbols",),
        timeout=timedelta(hours=3),
        description="BCTC năm + quý",
    ),
    Task(
        "build_fundamental",
        "features.fundamental",
        time(2, 0),
        days="sat",
        after=("update_financials",),
        timeout=timedelta(minutes=30),
        description="EPS, giá trị sổ sách/cp cho P/E, P/B so với ngành (build_market dùng)",
    ),
    Task(
        "build_fundamental_pit",
        "ml.research.fundamentals",
        time(2, 0),
        days="sat",
        after=("build_fundamental",),
        timeout=timedelta(minutes=30),
        description="BCTC quý theo ngày công bố cho nghiên cứu yếu tố (features/fundamental/pit.parquet)",
    ),
    Task(
        "update_corporate_actions",
        "pipelines.corporate_actions",
        time(2, 0),
        days="sat",
        args=("--group", *EXCHANGES),
        after=("update_financials",),
        timeout=timedelta(hours=5),
        description="Sự kiện quyền (~6,5 s/mã) + dựng lại giá gốc",
    ),
    Task(
        "rebuild_event_stats",
        "ml.event.stats",
        time(3, 0),
        days="sun",
        args=("--rebuild",),
        timeout=timedelta(minutes=45),
        description="Event study mọi tin + sự kiện có độ lớn → thống kê tác động (processed/event_stats.parquet)",
    ),
    Task(
        "data_quality_report",
        "scripts.data_quality_report",
        time(3, 0),
        days="sun",
        timeout=timedelta(hours=1),
        description="Báo cáo chất lượng giá (reports/data_quality/)",
    ),
)

BY_NAME = {t.name: t for t in TASKS}


def validate(tasks: tuple[Task, ...] = TASKS) -> None:
    names = [t.name for t in tasks]
    if len(set(names)) != len(names):
        raise ValueError("Tên task bị trùng")
    by = {t.name: t for t in tasks}
    for t in tasks:
        for dep in t.after:
            if dep not in by:
                raise ValueError(f"{t.name}: task phụ thuộc {dep!r} không tồn tại")
            if by[dep].days != t.days:
                raise ValueError(f"{t.name}: phụ thuộc {dep!r} phải cùng lịch ({t.days} ≠ {by[dep].days})")


validate()
