"""Đo tốc độ và chất lượng `pdf_extractor` trên một thư mục PDF, chạy song song như khi OCR hàng loạt.

    python -m scripts.ocr_benchmark <thư_mục_pdf> [--workers 4] [--pages 3] [--out kq.parquet]

Mốc 08/12/2026 (200 PDF tin quan trọng, 3 trang đầu, i5-11320H 4 nhân): 3,2 s/trang/luồng, 4 tiến trình →
0,85 s/trang; extract_quality trung vị ~0,9. Độ chính xác ký tự thì đo bằng `scripts.ocr_cer`.
"""

from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

from pipelines.cleaning import pdf_extractor as X


def _one(path: str, pages: int) -> dict:
    t0 = time.perf_counter()
    try:
        r = X.extract(path, max_pages=pages)
    except X.PdfError as e:
        return {"file": Path(path).name, "error": str(e)}
    return {
        "file": Path(path).name,
        "seconds": time.perf_counter() - t0,
        "pages_total": r.pages_total,
        "pages_read": len(r.pages),
        "ocr_pages": sum(p.source == "ocr" for p in r.pages),
        "text_pages": sum(p.source == "text" for p in r.pages),
        "rotated_pages": sum(p.rotated != 0 for p in r.pages),
        "content_source": r.content_source,
        "extract_quality": r.extract_quality,
        "chars": len(r.text),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("folder", type=Path)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--pages", type=int, default=X.MAX_PAGES)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()

    files = sorted(str(p) for p in args.folder.glob("*.pdf"))
    out = sys.stdout
    t0 = time.perf_counter()
    rows = []
    with ProcessPoolExecutor(args.workers, initializer=X.configure_worker) as ex:
        futs = [ex.submit(_one, f, args.pages) for f in files]
        for n, fut in enumerate(as_completed(futs), 1):
            rows.append(fut.result())
            if n % 20 == 0:
                out.write(f"{n}/{len(files)}  {time.perf_counter() - t0:.0f}s\n")
    wall = time.perf_counter() - t0

    df = pd.DataFrame(rows)
    if args.out:
        df.to_parquet(args.out)
    ok = df[df.get("error").isna()] if "error" in df else df
    pages = int(ok.pages_read.sum())
    out.write(
        f"\n{len(df)} file, {pages} trang, lỗi {len(df) - len(ok)} | {wall:.0f}s thực, {args.workers} tiến trình"
        f" → {wall / max(pages, 1):.2f} s/trang | 1 luồng: {ok.seconds.sum() / max(pages, 1):.2f} s/trang\n"
        f"nguồn: {ok.content_source.value_counts().to_dict()} | trang xoay lại: {int(ok.rotated_pages.sum())}\n"
        f"extract_quality: trung vị {ok.extract_quality.median():.3f}, < 0.5: {(ok.extract_quality < 0.5).sum()}\n"
    )


if __name__ == "__main__":
    main()
