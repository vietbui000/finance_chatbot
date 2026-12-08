"""Kiểm tra độ chính xác phân loại tin (`pipelines/news_types.py`) bằng mẫu gán nhãn tay (PROJECT_PLAN GĐ 8: ≥ 90%).

    python -m pipelines.news_audit sample            # → reports/labels/news_types_<ngày>.xlsx (300 tin) để duyệt
    python -m pipelines.news_audit score <file.xlsx> # → độ chính xác theo loại + tổng (trọng số theo tần suất thật)

Cách duyệt: cột `loai_dung` để trống nếu bot xếp đúng; sai thì chọn loại đúng trong danh sách thả xuống (sheet
"Các loại" giải thích từng loại). Tin không thuộc loại nào → `other`.

Mẫu chia theo loại bot đã gán (mỗi loại ít nhất MIN_PER_TYPE tin, còn lại theo căn bậc hai số tin) để loại hiếm cũng
được kiểm; độ chính xác tổng tính lại theo tỉ lệ thật của từng loại. Sửa luật sau khi xem mẫu → đo lại bằng **mẫu mới**
(seed khác), không đo lại trên mẫu đã dùng để sửa.
"""

from __future__ import annotations

import argparse
import logging
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from core import paths
from core.config import ROOT_DIR
from core.storage import get_storage

log = logging.getLogger(__name__)

LABEL_DIR = ROOT_DIR / "reports" / "labels"
SAMPLE_SIZE = 300
MIN_PER_TYPE = 8
TARGET = 0.90

TYPES: dict[str, str] = {
    "earnings": "Kết quả kinh doanh, BCTC, báo lãi/lỗ (đã thực hiện)",
    "guidance": "Kế hoạch / dự kiến lợi nhuận, doanh thu (chưa thực hiện)",
    "dividend_cash": "Cổ tức bằng tiền: chốt quyền, tạm ứng, chi trả",
    "dividend_stock": "Cổ tức bằng cổ phiếu, cổ phiếu thưởng, tăng vốn từ vốn chủ sở hữu",
    "issuance": "Phát hành thêm: chào bán, quyền mua, riêng lẻ, ESOP, trái phiếu chuyển đổi",
    "insider_trade": "Giao dịch của người nội bộ, người liên quan, cổ đông lớn",
    "buyback": "Mua lại cổ phiếu quỹ, bán cổ phiếu quỹ",
    "mna": "Mua bán, sáp nhập, thoái vốn, chuyển nhượng công ty con",
    "contract": "Hợp đồng / giao dịch lớn, dự án, trúng thầu",
    "trading_status": "Bị cảnh báo, kiểm soát, hạn chế, đình chỉ, huỷ niêm yết bắt buộc",
    "penalty": "Xử phạt hành chính (UBCK, thuế…)",
    "legal": "Kiện tụng, khởi tố, điều tra, tranh chấp",
    "audit_qualified": "Ý kiến kiểm toán ngoại trừ / từ chối / lưu ý",
    "agm": "Đại hội đồng cổ đông: mời họp, tài liệu, nghị quyết, biên bản",
    "board": "Nghị quyết / quyết định HĐQT khác",
    "personnel": "Bổ nhiệm, miễn nhiệm, từ nhiệm nhân sự",
    "listing": "Niêm yết, đăng ký giao dịch, chuyển sàn, thay đổi đăng ký niêm yết",
    "admin": "Hành chính: điều lệ, giấy phép, đổi địa chỉ, giải trình, CBTT định kỳ khác",
    "other": "Không thuộc loại nào ở trên",
}
COLUMNS = ["id", "ma", "ngay", "nguon", "tieu_de", "loai_bot", "loai_dung", "ghi_chu"]


def allocate(counts: pd.Series, total: int = SAMPLE_SIZE, minimum: int = MIN_PER_TYPE) -> pd.Series:
    """Số tin lấy mẫu cho mỗi loại: ít nhất `minimum` (hoặc hết nếu loại ít tin hơn), phần còn lại theo √(số tin)."""
    base = counts.clip(upper=minimum)
    rest = total - int(base.sum())
    w = np.sqrt(counts) / np.sqrt(counts).sum()
    extra = np.floor(w * max(rest, 0)).astype(int)
    out = (base + extra).clip(upper=counts)
    short = total - int(out.sum())
    for t in w.sort_values(ascending=False).index:  # bù phần làm tròn vào loại nhiều tin nhất
        if short <= 0:
            break
        add = min(short, int(counts[t] - out[t]))
        out[t] += add
        short -= add
    return out.astype(int)


def draw(news: pd.DataFrame, seed: int = 0, total: int = SAMPLE_SIZE) -> pd.DataFrame:
    n = news[news["news_type"].isin(TYPES)]
    alloc = allocate(n["news_type"].value_counts(), total)
    parts = [n[n["news_type"] == t].sample(k, random_state=seed) for t, k in alloc.items() if k > 0]
    s = pd.concat(parts).sample(frac=1, random_state=seed)  # trộn thứ tự để người duyệt không thấy theo nhóm
    when = pd.to_datetime(s["published_at"])
    return pd.DataFrame(
        {
            "id": s["news_id"].astype(str).to_numpy(),
            "ma": s["ticker"].astype(str).to_numpy(),
            "ngay": when.dt.strftime("%d/%m/%Y").to_numpy(),
            "nguon": s["source"].astype(str).to_numpy(),
            "tieu_de": s["title"].astype(str).to_numpy(),
            "loai_bot": s["news_type"].to_numpy(),
            "loai_dung": "",
            "ghi_chu": "",
        }
    )


def write_xlsx(sample: pd.DataFrame, path: Path) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    ws = wb.active
    ws.title = "Mẫu"
    ws.append(COLUMNS)
    for row in sample[COLUMNS].itertuples(index=False):
        ws.append(list(row))
    for c in ws[1]:
        c.font = Font(bold=True)
    widths = {"A": 14, "B": 7, "C": 11, "D": 10, "E": 90, "F": 16, "G": 16, "H": 30}
    for col, w in widths.items():
        ws.column_dimensions[col].width = w
    fill = PatternFill("solid", fgColor="FFF2CC")
    for r in range(2, len(sample) + 2):
        ws[f"E{r}"].alignment = Alignment(wrap_text=True, vertical="top")
        ws[f"G{r}"].fill = fill
    ws.freeze_panes = "A2"

    ref = wb.create_sheet("Các loại")
    ref.append(["loại", "nghĩa"])
    for k, v in TYPES.items():
        ref.append([k, v])
    ref.column_dimensions["A"].width = 18
    ref.column_dimensions["B"].width = 90
    ref.append([])
    ref.append(["Cách duyệt", "Bot xếp đúng → để trống cột loai_dung. Sai → chọn loại đúng ở danh sách thả xuống."])

    dv = DataValidation(type="list", formula1=f"='Các loại'!$A$2:$A${len(TYPES) + 1}", allow_blank=True)
    ws.add_data_validation(dv)
    dv.add(f"G2:G{len(sample) + 1}")
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def score(labeled: pd.DataFrame, population: pd.Series) -> tuple[pd.DataFrame, float, pd.DataFrame]:
    """(độ chính xác theo loại bot gán, độ chính xác tổng theo tỉ lệ thật, các tin sai).
    `population`: số tin mỗi loại."""
    df = labeled.copy()
    df["loai_dung"] = df["loai_dung"].fillna("").astype(str).str.strip()
    bad = df[(df["loai_dung"] != "") & ~df["loai_dung"].isin(TYPES)]
    if len(bad):
        raise ValueError(f"Loại không hợp lệ ở {len(bad)} dòng: {sorted(bad['loai_dung'].unique())}")
    df["true"] = df["loai_dung"].where(df["loai_dung"] != "", df["loai_bot"])
    df["ok"] = df["true"] == df["loai_bot"]
    g = df.groupby("loai_bot")
    per = pd.DataFrame({"n": g.size(), "dung": g["ok"].sum(), "ty_le": g["ok"].mean()})
    share = population.reindex(per.index).fillna(0)
    per["ti_trong"] = share / share.sum()
    overall = float((per["ty_le"] * per["ti_trong"]).sum())
    wrong = df[~df["ok"]][["ma", "tieu_de", "loai_bot", "true", "ghi_chu"]]
    return per.sort_values("ty_le"), overall, wrong


def main(argv: list[str] | None = None) -> None:
    from core.log import setup_logging

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--size", type=int, default=SAMPLE_SIZE)
    sc = sub.add_parser("score")
    sc.add_argument("file", type=Path)
    args = ap.parse_args(argv)
    setup_logging(to_file=False)
    cols = ["news_id", "ticker", "title", "source", "published_at", "news_type"]
    news = get_storage().read_parquet(paths.EVENTS_NEWS, columns=cols)
    if args.cmd == "sample":
        out = LABEL_DIR / f"news_types_{date.today():%Y%m%d}_seed{args.seed}.xlsx"
        write_xlsx(draw(news, args.seed, args.size), out)
        log.info("Mẫu %d tin → %s", args.size, out)
        return
    per, overall, wrong = score(pd.read_excel(args.file, sheet_name="Mẫu", dtype=str), news["news_type"].value_counts())
    with pd.option_context("display.width", 200, "display.max_colwidth", 90):
        log.info("Theo loại bot gán:\n%s", per)
        log.info("Tin sai (%d):\n%s", len(wrong), wrong)
    log.info("Độ chính xác (theo tỉ lệ thật): %.1f%% — mục tiêu ≥ %.0f%%", overall * 100, TARGET * 100)


if __name__ == "__main__":
    main()
