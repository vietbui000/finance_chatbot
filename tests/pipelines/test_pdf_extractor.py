import ctypes
import hashlib
import io
import shutil
from pathlib import Path

import matplotlib
import pypdfium2 as pdfium
import pypdfium2.raw as R
import pytest
from PIL import Image, ImageDraw

from pipelines.cleaning import pdf_extractor as X
from scripts import ocr_cer

VN = (
    "Công ty Cổ phần Đầu tư và Công nghiệp Tân Tạo thực hiện công bố thông tin báo cáo tài chính quý 2 năm 2026 "
    "với Sở Giao dịch Chứng khoán Hà Nội như sau"
)
NO_MARKS = "BAo cAo tAi chInh qUy 2 nAm 2026 cOng ty cO phAn dAu tu vA cOng nghiEp tAn tAo thUc hiEn cOng bO thOng tin"
TCVN3 = "C«ng ty cæ phÇn ®Çu t­ vµ c«ng nghiÖp T©n T¹o thùc hiÖn c«ng bè th«ng tin b¸o c¸o tµi chÝnh quý 2 n¨m 2026"
ENGLISH = "Pursuant to the provisions of Circular No. 96/2020/TT-BTC dated November 16, 2020 of the Ministry of Finance"
FONT = Path(matplotlib.get_data_path(), "fonts", "ttf", "DejaVuSans.ttf").read_bytes()


def text_pdf(pages: list[list[str]]) -> bytes:
    """PDF có lớp chữ thật (font TrueType nhúng, giữ dấu tiếng Việt)."""
    pdf = pdfium.PdfDocument.new()
    buf = (ctypes.c_uint8 * len(FONT)).from_buffer_copy(FONT)
    font = R.FPDFText_LoadFont(pdf.raw, buf, len(FONT), R.FPDF_FONT_TRUETYPE, 1)
    for lines in pages:
        page = pdf.new_page(595, 842)
        for k, s in enumerate(lines):
            obj = R.FPDFPageObj_CreateTextObj(pdf.raw, font, ctypes.c_float(9))
            ws = ctypes.create_string_buffer((s + "\x00").encode("utf-16-le"))
            R.FPDFText_SetText(obj, ctypes.cast(ws, ctypes.POINTER(R.FPDF_WCHAR)))
            R.FPDFPageObj_Transform(obj, 1, 0, 0, 1, 30, 800 - 14 * k)
            R.FPDFPage_InsertObject(page.raw, obj)
        R.FPDFPage_GenerateContent(page.raw)
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


def scan_pdf(n: int) -> bytes:
    """PDF chỉ có ảnh (như bản scan), không có lớp chữ."""
    imgs = []
    for k in range(n):
        im = Image.new("L", (595, 842), 255)
        ImageDraw.Draw(im).text((40, 40), f"TRANG {k + 1}", fill=0)
        imgs.append(im)
    out = io.BytesIO()
    imgs[0].save(out, format="PDF", save_all=True, append_images=imgs[1:], resolution=72)
    return out.getvalue()


class FakeEngine:
    name = "fake"

    def __init__(self, text="Nội dung OCR của trang", conf=90.0, rotated=0, fail_on=()):
        self.calls = 0
        self.text, self.conf, self.rotated, self.fail_on = text, conf, rotated, set(fail_on)

    def ocr(self, image):
        self.calls += 1
        if self.calls in self.fail_on:
            raise RuntimeError("Tesseract process timeout")
        return X.OcrResult(f"{self.text} {self.calls}", self.conf, self.rotated)


class NoOcr:
    name = "none"

    def ocr(self, image):
        raise AssertionError("không được OCR trang có lớp chữ tốt")


# ---------------------------------------------------------------- lớp chữ


@pytest.mark.parametrize(
    ("text", "usable"),
    [
        (VN, True),
        (NO_MARKS, False),  # lớp chữ của máy scan, mất dấu
        (TCVN3, False),  # font cũ
        (ENGLISH, False),  # tiếng Anh → OCR lại
        ("Công ty Cổ phần", False),  # quá ngắn
        ("", False),
        ("1.234.567 8.901.234 " * 10, False),  # chỉ có số
    ],
)
def test_text_layer_usable(text, usable):
    assert X.text_layer_usable(text) is usable


# ---------------------------------------------------------------- điểm chất lượng


def test_quality_weights_pages_by_chars_and_penalises_short_text():
    pages = [X.PageResult(0, "text", 300, 1.0), X.PageResult(1, "ocr", 100, 0.6, 60)]
    assert X.quality(pages) == pytest.approx(0.9)
    assert X.quality([X.PageResult(0, "ocr", 100, 0.9, 90)]) == pytest.approx(0.45)  # 100/200 ký tự
    assert X.quality([X.PageResult(0, "empty", 0, 0.0)]) == 0.0
    assert X.quality([]) == 0.0


# ---------------------------------------------------------------- extract


def test_text_layer_pdf_is_used_without_ocr():
    data = text_pdf([[VN, VN]])
    r = X.extract(data, engine=NoOcr())
    assert r.content_source == "pdf_text"
    assert [p.source for p in r.pages] == ["text"]
    assert "Cổ phần Đầu tư" in r.text
    assert r.extract_quality == 1.0
    assert r.engine is None
    assert r.pdf_sha256 == hashlib.sha256(data).hexdigest()


def test_scan_pdf_is_ocrd_and_only_first_pages_read():
    eng = FakeEngine(text="x" * 300)
    r = X.extract(scan_pdf(5), engine=eng, max_pages=3)
    assert r.pages_total == 5
    assert eng.calls == 3
    assert [p.source for p in r.pages] == ["ocr"] * 3
    assert r.content_source == "pdf_ocr"
    assert r.extract_quality == pytest.approx(0.9)
    assert r.engine == "fake"
    assert r.text.count("x" * 300) == 3


def test_mixed_pdf_ocrs_only_pages_whose_text_layer_is_bad():
    eng = FakeEngine()
    r = X.extract(text_pdf([[VN, VN], [NO_MARKS, NO_MARKS], [TCVN3, TCVN3]]), engine=eng)
    assert [p.source for p in r.pages] == ["text", "ocr", "ocr"]
    assert eng.calls == 2
    assert r.content_source == "pdf_ocr"
    assert "BAo cAo" not in r.text and "Nội dung OCR" in r.text


def test_use_text_layer_false_forces_ocr():
    eng = FakeEngine()
    r = X.extract(text_pdf([[VN, VN]]), engine=eng, use_text_layer=False)
    assert eng.calls == 1 and r.content_source == "pdf_ocr"


def test_ocr_timeout_skips_page_and_keeps_others():
    r = X.extract(scan_pdf(3), engine=FakeEngine(fail_on={2}))
    assert [p.source for p in r.pages] == ["ocr", "empty", "ocr"]
    assert r.content_source == "pdf_ocr"


class Blank:
    name = "blank"

    def ocr(self, image):
        return X.OcrResult("", 0.0)


def test_empty_ocr_gives_pdf_empty():
    r = X.extract(scan_pdf(2), engine=Blank())
    assert r.content_source == "pdf_empty"
    assert r.extract_quality == 0.0
    assert r.text == ""


def test_rotation_is_reported_per_page():
    r = X.extract(scan_pdf(1), engine=FakeEngine(rotated=180))
    assert r.pages[0].rotated == 180


def test_rejects_oversized_and_invalid_pdf(monkeypatch):
    monkeypatch.setattr(X, "MAX_BYTES", 10)
    with pytest.raises(X.PdfError, match="vượt giới hạn"):
        X.extract(b"%PDF-1.4" + b"0" * 20)
    monkeypatch.undo()
    with pytest.raises(X.PdfError, match="không mở được"):
        X.extract(b"day khong phai pdf")


def test_extract_accepts_path(tmp_path):
    p = tmp_path / "a.pdf"
    p.write_bytes(text_pdf([[VN, VN]]))
    assert X.extract(p, engine=NoOcr()).content_source == "pdf_text"


def test_large_pages_are_rendered_within_max_side():
    pdf = pdfium.PdfDocument.new()
    pdf.new_page(2384, 3370)  # A0
    img = X.render_page(pdf[0])
    assert max(img.size) <= X.MAX_SIDE
    pdf.new_page(595, 842)  # A4 ở 300 DPI
    w, h = X.render_page(pdf[1]).size
    assert abs(w - 2480) <= 1 and abs(h - 3508) <= 1


# ---------------------------------------------------------------- xoay trang (không cần Tesseract)


class _Scripted(X.TesseractEngine):
    def __init__(self, confs, osd=0):
        super().__init__()
        self.confs, self.osd, self.osd_calls = list(confs), osd, 0

    def _read(self, image):
        return X.OcrResult("chữ", self.confs.pop(0))

    def _osd_angle(self, image):
        self.osd_calls += 1
        return self.osd


def test_good_page_is_not_rotated():
    e = _Scripted([90])
    r = e.ocr(Image.new("L", (10, 20)))
    assert (r.rotated, e.osd_calls) == (0, 0)


def test_low_confidence_page_keeps_rotation_only_if_clearly_better():
    assert _Scripted([37, 93]).ocr(Image.new("L", (10, 20))).rotated == 180  # OSD không chắc → mặc định 180
    assert _Scripted([40, 85], osd=90).ocr(Image.new("L", (10, 20))).rotated == 90
    r = _Scripted([50, 53]).ocr(Image.new("L", (10, 20)))  # hơn chưa đủ ROTATE_GAIN
    assert (r.rotated, r.conf) == (0, 50)


# ---------------------------------------------------------------- Tesseract thật

needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="chưa cài Tesseract")


@needs_tesseract
def test_tesseract_reads_vietnamese_fixture():
    d = ocr_cer.GT_DIR
    hyp = X.TesseractEngine().ocr(Image.open(d / "038.png")).text
    s = ocr_cer.score("038", (d / "038.gt.txt").read_text("utf-8"), (d / "038.ocr_vie.txt").read_text("utf-8"), hyp)
    assert s.cer < 0.05


@needs_tesseract
def test_tesseract_fixes_upside_down_page():
    img = Image.open(ocr_cer.GT_DIR / "016.png").rotate(180)
    r = X.TesseractEngine().ocr(img)
    assert r.rotated == 180
    assert "Chứng khoán" in r.text


@needs_tesseract
@pytest.mark.integration
def test_cer_on_all_fixtures_meets_phase3_target():
    assert ocr_cer.total_cer(ocr_cer.run(X.TesseractEngine())) < 0.05
