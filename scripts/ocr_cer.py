"""Đo CER của bộ OCR trên 20 dải ảnh scan có văn bản chuẩn (tests/fixtures/ocr_gt).

    python -m scripts.ocr_cer                # Tesseract vie, như pdf_extractor dùng
    python -m scripts.ocr_cer --lang vie+eng

Chạy lại mỗi khi đổi cấu hình OCR (ngôn ngữ, DPI, bộ OCR khác). Mốc 08/12/2026: vie 3,73%, vie+eng 6,11%.
Tiêu chí GĐ3: CER < 5%. Quy ước văn bản chuẩn: tests/fixtures/ocr_gt/README.md.
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
from rapidfuzz import fuzz
from rapidfuzz.distance import Levenshtein

from core.config import ROOT_DIR
from pipelines.cleaning.pdf_extractor import OcrEngine, TesseractEngine

GT_DIR = ROOT_DIR / "tests" / "fixtures" / "ocr_gt"
SKIP, NOISE = "#SKIP", "#NOISE"
MATCH_MIN = 50  # độ giống tối thiểu để coi một dòng OCR là dòng #SKIP tương ứng


def norm(s: str) -> str:
    """Chuẩn hoá trước khi so: NFC, gạch nối/nháy về một kiểu, gộp khoảng trắng."""
    s = unicodedata.normalize("NFC", s)
    s = re.sub(r"[–—−‒]", "-", s)
    s = re.sub(r"[’‘`´]", "'", s)
    s = re.sub(r"[“”]", '"', s)
    return re.sub(r"\s+", " ", s).strip()


def strip_marks(s: str) -> str:
    s = unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def _lines(text: str) -> list[str]:
    return [x for x in text.splitlines() if x.strip()]


@dataclass(frozen=True)
class Score:
    name: str
    ref_chars: int
    errors: int
    errors_no_marks: int

    @property
    def cer(self) -> float:
        return self.errors / self.ref_chars


def score(name: str, gt_text: str, ref_ocr_text: str, hyp_text: str) -> Score:
    """So OCR với văn bản chuẩn, sau khi bỏ khỏi OCR các dòng ứng với `#SKIP` (chữ viết tay, dòng bị cắt).

    `ref_ocr_text` là OCR lúc chép chuẩn, thẳng hàng theo dòng với file chuẩn; dòng `#SKIP` thứ k ứng với dòng k
    của nó, và được tìm lại trong OCR mới bằng so khớp mờ. `#NOISE`: OCR ra rác ở chỗ không có chữ, chuẩn là
    rỗng — rác vẫn bị tính lỗi.
    """
    gt = _lines(gt_text)
    ref = _lines(ref_ocr_text)
    if any(x == SKIP for x in gt) and len(ref) != len(gt):
        raise ValueError(f"{name}: file chuẩn có {SKIP} nhưng không thẳng hàng với OCR tham chiếu")
    hyp = _lines(hyp_text)
    for k, x in enumerate(gt):
        if x != SKIP or not hyp:
            continue
        best = max(range(len(hyp)), key=lambda j: fuzz.ratio(hyp[j], ref[k]))
        if fuzz.ratio(hyp[best], ref[k]) >= MATCH_MIN:
            hyp.pop(best)
    r = norm(" ".join(x for x in gt if not x.startswith("#")))
    h = norm(" ".join(hyp))
    return Score(name, len(r), Levenshtein.distance(h, r), Levenshtein.distance(strip_marks(h), strip_marks(r)))


def run(engine: OcrEngine, gt_dir: Path = GT_DIR) -> list[Score]:
    out = []
    for gt_file in sorted(gt_dir.glob("*.gt.txt")):
        name = gt_file.name.removesuffix(".gt.txt")
        hyp = engine.ocr(Image.open(gt_dir / f"{name}.png")).text
        ref = (gt_dir / f"{name}.ocr_vie.txt").read_text(encoding="utf-8")
        out.append(score(name, gt_file.read_text(encoding="utf-8"), ref, hyp))
    return out


def total_cer(scores: list[Score]) -> float:
    return sum(s.errors for s in scores) / sum(s.ref_chars for s in scores)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lang", default="vie")
    args = ap.parse_args()
    scores = run(TesseractEngine(args.lang))
    out = sys.stdout
    for s in scores:
        out.write(f"{s.name}  CER {s.cer:6.2%}  bỏ dấu {s.errors_no_marks / s.ref_chars:6.2%}  ({s.ref_chars} ký tự)\n")
    cer = total_cer(scores)
    nm = sum(s.errors_no_marks for s in scores) / sum(s.ref_chars for s in scores)
    ok = sum(s.cer <= 0.05 for s in scores)
    out.write(
        f"\n{args.lang}: CER gộp {cer:.2%} | file ≤ 5%: {ok}/{len(scores)} | bỏ dấu {nm:.2%}"
        f" → lỗi do dấu ≈ {(cer - nm) / cer:.0%} | {sum(s.ref_chars for s in scores)} ký tự\n"
    )


if __name__ == "__main__":
    main()
