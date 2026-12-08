"""Trích nội dung PDF tin tức: lớp chữ nếu dùng được, không thì OCR (ARCHITECTURE §6.1).

    r = extract(pdf_bytes)  # hoặc đường dẫn tới file
    r.text, r.content_source, r.extract_quality, r.pdf_sha256

Đo trên 200 PDF mẫu (PROJECT_PLAN GĐ3, 08/12/2026): ~95% PDF tin quan trọng là bản scan hoặc có lớp chữ
hỏng dấu, nên **OCR là đường chính**; lớp chữ chỉ được dùng khi qua kiểm tra dấu tiếng Việt.
Tesseract `vie` 300 DPI: CER 3,7% trên 20 bản scan (`scripts/ocr_cer.py`); ~3,2 s/trang/luồng.
Chữ viết tay (số công văn, ngày ký) OCR đọc sai gần hết — đừng lấy các trường đó từ OCR.

Hàm chạy đồng bộ và nặng CPU: chạy hàng loạt thì gọi trong tiến trình con (`ProcessPoolExecutor`), mỗi tiến
trình 1 luồng Tesseract (`OMP_THREAD_LIMIT=1`, `configure_worker`).
"""

from __future__ import annotations

import hashlib
import logging
import os
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

import pypdfium2 as pdfium
import pytesseract
from PIL import Image

from core.config import get_settings

log = logging.getLogger(__name__)

DPI = 300
MAX_SIDE = 4400  # px; trang khổ lớn bị thu nhỏ để OCR không chậm vô ích (A4 ở 300 DPI là 3508)
MAX_PAGES = 3  # đọc vài trang đầu: đủ cho nội dung chính của tin, OCR tốn ~3 s/trang
MAX_BYTES = 50_000_000  # 3% PDF mẫu > 20 MB (BCTC dài, tới 26 MB); chỉ đọc vài trang đầu nên không chậm
PAGE_TIMEOUT = 60  # giây OCR mỗi trang

# Lớp chữ có sẵn
MIN_TEXT_CHARS = 100  # ít hơn: coi như trang scan
MIN_VN_SHARE = 0.08  # tỉ lệ chữ có dấu; văn bản tiếng Việt thật ~0,26, lớp chữ mất dấu < 0,03
MAX_LEGACY_SHARE = 0.02  # ký tự của font TCVN3/VNI cũ ("C«ng ty cæ phÇn")

# OCR
LOW_CONF = 60  # dưới mức này thì thử xoay trang (bản scan lộn ngược cho ~37)
ROTATE_GAIN = 5  # bản xoay phải hơn ít nhất chừng này điểm tin cậy mới được giữ
SHORT_TEXT = 200  # ký tự; ngắn hơn thì extract_quality bị giảm theo tỉ lệ

VN_MARK = frozenset("ăâđêôơưàáạảãằắặẳẵầấậẩẫèéẹẻẽềếệểễìíịỉĩòóọỏõồốộổỗờớợởỡùúụủũừứựửữỳýỵỷỹ")
# Ký tự Latin-1 mà font TCVN3/VNI dùng thay chữ Việt, nhưng không có trong chữ Việt Unicode
LEGACY = frozenset("¸µ¶¹¨¾¼½ÆÇÎÏÑªÖØÜÞßäåæçëîïñöøûüþ¬®«»")

PageSource = Literal["text", "ocr", "empty"]
ContentSource = Literal["pdf_text", "pdf_ocr", "pdf_empty"]


class PdfError(Exception):
    """PDF không đọc được hoặc vượt giới hạn — ghi log rồi bỏ qua tin này."""


@dataclass(frozen=True)
class OcrResult:
    text: str
    conf: float  # độ tin cậy trung bình theo từ, 0–100
    rotated: int = 0  # độ đã xoay ảnh để đọc (0 nếu giữ nguyên)


class OcrEngine(Protocol):
    """Interface để thay Tesseract bằng VietOCR/PaddleOCR mà không sửa phần còn lại."""

    name: str

    def ocr(self, image: Image.Image) -> OcrResult: ...


@dataclass(frozen=True)
class PageResult:
    index: int  # từ 0
    source: PageSource
    chars: int
    quality: float  # 0–1
    conf: float | None = None
    rotated: int = 0


@dataclass(frozen=True)
class Extraction:
    pdf_sha256: str
    pages_total: int
    pages: tuple[PageResult, ...]
    text: str
    content_source: ContentSource
    extract_quality: float  # 0–1; < 0.5 thì lưu nhưng không dùng làm feature (ARCHITECTURE §6.1)
    engine: str | None = None  # bộ OCR đã dùng, None nếu không OCR trang nào
    meta: dict = field(default_factory=dict)


# ---------------------------------------------------------------- lớp chữ


def text_layer_usable(text: str) -> bool:
    """Lớp chữ dùng được: đủ dài, có dấu tiếng Việt, không phải font TCVN3/VNI cũ.

    Lớp chữ do máy scan tự OCR thường mất dấu ("BAo cAo vt NGiy") → không qua. Lớp chữ tiếng Anh cũng không
    qua (bị OCR lại) — chấp nhận được vì hiếm và OCR đọc tiếng Anh tốt.
    """
    t = unicodedata.normalize("NFC", text).strip()
    if len(t) < MIN_TEXT_CHARS:
        return False
    letters = [c for c in t.lower() if c.isalpha()]
    if not letters:
        return False
    if sum(c in LEGACY for c in t) / len(letters) > MAX_LEGACY_SHARE:
        return False
    return sum(c in VN_MARK for c in letters) / len(letters) >= MIN_VN_SHARE


# ---------------------------------------------------------------- OCR


class TesseractEngine:
    """Tesseract qua pytesseract. Trang có độ tin cậy thấp thì thử xoay theo OSD (mặc định 180°).

    OSD của Tesseract nhận ra trang lộn ngược nhưng với độ tin cậy rất thấp (~0,8), nên không xoay theo OSD
    ngay mà chỉ thử khi OCR lần đầu kém, rồi giữ bản nào tin cậy hơn.
    """

    def __init__(self, lang: str = "vie", *, timeout: int = PAGE_TIMEOUT, try_rotate: bool = True):
        self.lang = lang
        self.timeout = timeout
        self.try_rotate = try_rotate
        self.name = f"tesseract-{lang}"
        cmd = get_settings().tesseract_cmd
        if cmd:
            pytesseract.pytesseract.tesseract_cmd = cmd

    def ocr(self, image: Image.Image) -> OcrResult:
        first = self._read(image)
        if not self.try_rotate or first.conf >= LOW_CONF or not first.text:
            return first
        angle = self._osd_angle(image) or 180
        second = self._read(image.rotate(-angle, expand=True))
        if second.conf >= first.conf + ROTATE_GAIN:
            return OcrResult(second.text, second.conf, angle)
        return first

    def _read(self, image: Image.Image) -> OcrResult:
        d = pytesseract.image_to_data(image, lang=self.lang, timeout=self.timeout, output_type=pytesseract.Output.DICT)
        lines: list[list[str]] = []
        confs: list[float] = []
        key = None
        for word, conf, block, par, line in zip(
            d["text"], d["conf"], d["block_num"], d["par_num"], d["line_num"], strict=True
        ):
            if not word.strip():
                continue
            if (block, par, line) != key:
                lines.append([])
                key = (block, par, line)
            lines[-1].append(word)
            if float(conf) >= 0:
                confs.append(float(conf))
        text = unicodedata.normalize("NFC", "\n".join(" ".join(x) for x in lines))
        return OcrResult(text, sum(confs) / len(confs) if confs else 0.0)

    def _osd_angle(self, image: Image.Image) -> int:
        try:
            o = pytesseract.image_to_osd(
                image,
                config="--psm 0 -c min_characters_to_try=5",
                timeout=self.timeout,
                output_type=pytesseract.Output.DICT,
            )
        except (pytesseract.TesseractError, RuntimeError):
            return 0
        return int(o.get("rotate", 0))


def configure_worker() -> None:
    """Gọi đầu mỗi tiến trình con khi OCR song song: 1 luồng Tesseract/tiến trình nhanh hơn để nó tự chia luồng."""
    os.environ["OMP_THREAD_LIMIT"] = "1"


# ---------------------------------------------------------------- PDF


def render_page(page: pdfium.PdfPage, dpi: int = DPI, max_side: int = MAX_SIDE) -> Image.Image:
    w, h = page.get_size()  # điểm (1/72 inch)
    scale = min(dpi / 72, max_side / max(w, h, 1))
    return page.render(scale=scale, grayscale=True).to_pil()


def extract(
    source: bytes | str | Path,
    *,
    max_pages: int = MAX_PAGES,
    engine: OcrEngine | None = None,
    use_text_layer: bool = True,
) -> Extraction:
    """Đọc `max_pages` trang đầu; từng trang chọn lớp chữ hoặc OCR (một file có thể lẫn cả hai)."""
    data = Path(source).read_bytes() if isinstance(source, str | Path) else source
    if len(data) > MAX_BYTES:
        raise PdfError(f"PDF {len(data) / 1e6:.1f} MB vượt giới hạn {MAX_BYTES / 1e6:g} MB")
    sha = hashlib.sha256(data).hexdigest()
    try:
        pdf = pdfium.PdfDocument(data)
    except pdfium.PdfiumError as e:
        raise PdfError(f"không mở được PDF: {e}") from e

    ocr_engine = engine
    used_ocr = False
    pages: list[PageResult] = []
    texts: list[str] = []
    try:
        total = len(pdf)
        for k in range(min(total, max_pages)):
            page = pdf[k]
            layer = ""
            if use_text_layer:
                textpage = page.get_textpage()
                layer = textpage.get_text_range()
                textpage.close()
            if layer and text_layer_usable(layer):
                t = unicodedata.normalize("NFC", layer).strip()
                pages.append(PageResult(k, "text", len(t), 1.0))
                texts.append(t)
                continue
            ocr_engine = ocr_engine or TesseractEngine()
            image = render_page(page)
            try:
                r = ocr_engine.ocr(image)
            except RuntimeError as e:  # pytesseract báo timeout bằng RuntimeError
                log.warning("OCR trang %d bỏ qua (%s): %s", k + 1, sha[:12], e)
                pages.append(PageResult(k, "empty", 0, 0.0))
                continue
            used_ocr = True
            t = r.text.strip()
            pages.append(PageResult(k, "ocr" if t else "empty", len(t), r.conf / 100, r.conf, r.rotated))
            if t:
                texts.append(t)
    finally:
        pdf.close()

    text = "\n\n".join(texts)
    return Extraction(
        pdf_sha256=sha,
        pages_total=total,
        pages=tuple(pages),
        text=text,
        content_source=_content_source(pages),
        extract_quality=quality(pages),
        engine=ocr_engine.name if used_ocr and ocr_engine else None,
    )


def _content_source(pages: list[PageResult]) -> ContentSource:
    sources = {p.source for p in pages}
    if "ocr" in sources:
        return "pdf_ocr"
    if "text" in sources:
        return "pdf_text"
    return "pdf_empty"


def quality(pages: list[PageResult] | tuple[PageResult, ...]) -> float:
    """Điểm 0–1: trung bình chất lượng từng trang theo số ký tự, giảm khi tổng nội dung quá ngắn.

    Trang lớp chữ qua kiểm tra dấu = 1; trang OCR = độ tin cậy Tesseract / 100 (trang lộn ngược chưa xoay
    ~0,37, bản scan tốt ~0,9). Không dùng từ điển âm tiết vì văn bản tiếng Anh sẽ bị chấm oan.
    """
    chars = sum(p.chars for p in pages)
    if not chars:
        return 0.0
    q = sum(p.quality * p.chars for p in pages) / chars
    return round(q * min(1.0, chars / SHORT_TEXT), 3)
