# Văn bản chuẩn để đo OCR

20 dải ảnh cắt từ trang đầu của 20 PDF tin (bản scan, chọn ngẫu nhiên trong mẫu 200 PDF của GĐ3, 08/12/2026),
kèm văn bản chép tay theo ảnh. Dùng cho `python -m scripts.ocr_cer` (tiêu chí GĐ3: CER < 5%).

| File | Nội dung |
|---|---|
| `NNN.png` | Dải ảnh xám, 300 DPI (trang khổ lớn thu nhỏ theo `MAX_SIDE` của `pdf_extractor`). Với trang bìa ít chữ thì lấy trang 2. |
| `NNN.gt.txt` | Văn bản chuẩn: đúng từng ký tự in trên ảnh, theo thứ tự dòng của Tesseract (tiêu đề hai cột ghép trái + phải trên một dòng). |
| `NNN.ocr_vie.txt` | OCR Tesseract `vie` lúc chép chuẩn — chỉ dùng để tìm lại các dòng `#SKIP` trong OCR mới. |

Quy ước trong `NNN.gt.txt`:

- `#SKIP` — bỏ dòng này ở cả hai phía: dòng có **chữ viết tay** (số công văn, ngày ký), dòng **bị cắt dở** ở mép
  ảnh, logo. File có `#SKIP` phải thẳng hàng từng dòng với `NNN.ocr_vie.txt`.
- `#NOISE` — OCR ra rác ở chỗ không có chữ (gạch chân, con dấu); chuẩn là rỗng, rác vẫn tính lỗi.
- Ghi đúng nội dung in, kể cả lỗi chính tả của văn bản gốc ("Viancomin", "cố phiếu").
- Gạch nối dài (–, —) viết thành `-`; khoảng trắng liên tiếp được gộp khi chấm.

Nguồn: tài liệu công bố thông tin công khai trên HNX/HOSE (qua máy chủ FiinGroup/StoxPlus).
