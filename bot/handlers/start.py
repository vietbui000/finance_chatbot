"""/start và /help — giới thiệu cho người mới."""

from __future__ import annotations

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from bot import wording

START_TEXT = f"""👋 <b>Chào bạn!</b> Mình là bot tra cứu cổ phiếu Việt Nam (HOSE, HNX, UPCOM).

Mình giúp bạn xem nhanh tình hình một mã bằng ngôn ngữ dễ hiểu — dành cho cả người mới bắt đầu.

<b>Thử ngay:</b>
• /tongquan FPT — <b>tổng quan một mã</b>: xu hướng, rủi ro quy ra tiền, tin, định giá
• /kiemtra FPT — kiểm tra rủi ro ✅/⚠️/❌ trước khi quan tâm tới một mã
• /thitruong — thị trường chung đang tăng, giảm hay đi ngang
• /xephang — xếp hạng thử nghiệm: 10 mã đứng đầu theo yếu tố đã kiểm chứng, kèm rủi ro
• /danhmuc — nhập danh mục để xem mức lỗ có thể xảy ra, đa dạng hoá thật hay giả
• /gia FPT — giá phiên gần nhất và biểu đồ 3 tháng
• /tin FPT — tin mới nhất, kèm link bài gốc và file PDF
• /tacdong FPT — giá đã phản ứng thế nào với các tin gần đây, loại tin đó trước đây thường ra sao
• /bctc FPT — báo cáo tài chính quý gần nhất, kèm giải thích chỉ số
• /kythuat FPT — chỉ báo kỹ thuật, diễn giải bằng lời
• /giaithich P/E — giải thích thuật ngữ cho người mới

<b>Sắp có:</b> cảnh báo biến động, dự báo xác suất nhiều khung thời gian.

Gõ /help để xem hướng dẫn.

{wording.DISCLAIMER}"""

HELP_TEXT = f"""📖 <b>Hướng dẫn</b>

<b>/tongquan &lt;mã&gt;</b> — thẻ tổng quan, ví dụ <code>/tongquan FPT</code>
  • 🚦 Dòng tóm tắt: xu hướng (tích cực / trung tính / tiêu cực) và rủi ro (thấp / trung bình / cao)
  • Thị trường chung và ngành, định giá, tin quan trọng gần nhất
  • Rủi ro quy ra tiền: 10 triệu đồng trong một tháng xấu có thể còn bao nhiêu
  • Đèn chỉ tóm tắt trạng thái, <b>không</b> phải tín hiệu mua/bán

<b>/kiemtra &lt;mã&gt;</b> — danh sách kiểm tra rủi ro, ví dụ <code>/kiemtra FPT</code>
  • Thanh khoản, diện cảnh báo, biến động, tin tức, định giá so với ngành, sự kiện sắp tới
  • Công thức cỡ vị thế với con số bạn tự chọn: <code>/kiemtra FPT 2 7</code> \
(mất tối đa 2% vốn, cắt lỗ −7%)

<b>/thitruong</b> — trạng thái thị trường, độ rộng, ngành mạnh/yếu
  • <code>/thitruong dangky</code>: nhận tóm tắt sau mỗi phiên (~17:15); <code>/thitruong huy</code> để thôi

<b>/danhmuc</b> — danh mục tự nhập, ví dụ <code>/danhmuc FPT 1000 VCB 500</code>
  • Tỉ trọng theo mã/ngành, mức lỗ trong một tháng xấu quy ra tiền, tương quan giữa các mã
  • Bot chỉ lưu mã + khối lượng bạn gõ; <code>/danhmuc xoa FPT</code> để bỏ mã
  • <code>/danhmuc phanbo</code> hoặc <code>/danhmuc phanbo FPT VCB HPG MWG 200tr</code>: chia tỉ trọng \
theo rủi ro (chia đều / theo dao động / cân bằng rủi ro) kèm mức lỗ tháng xấu của từng cách

<b>/xoadulieu</b> — xoá mọi dữ liệu bot lưu về bạn (danh mục, đăng ký, cài đặt)

<b>/xephang [ngành]</b> — xếp hạng <b>thử nghiệm</b>, ví dụ <code>/xephang</code>, <code>/xephang ngân hàng</code>
  • Điểm 0–100 từ 2 yếu tố đã kiểm chứng trên dữ liệu từ 2013: dao động thấp, giá gần đỉnh 52 tuần
  • Mỗi mã kèm dao động, khoảng cách tới đỉnh và dấu hiệu thống kê; kèm kết quả kiểm chứng trong quá khứ
  • Không phải dự báo cho từng mã — bảng chưa xét BCTC, tin tức, định giá

<b>/gia &lt;mã&gt;</b> — giá phiên gần nhất, ví dụ <code>/gia FPT</code>
  • Giá đóng cửa, thay đổi so với phiên trước
  • Khối lượng so với trung bình 20 phiên
  • Vùng giá cao/thấp nhất 52 tuần
  • Biểu đồ nến 3 tháng, đường trung bình 20 phiên

<b>/tin &lt;mã&gt;</b> — 8 tin mới nhất, ví dụ <code>/tin FPT</code>
  • ✅ chính thức: công bố trên kênh của Sở giao dịch (HOSE, HNX…)
  • 🟢 có tài liệu: nguồn khác nhưng kèm PDF nói đúng về công ty
  • ⚪ chưa xác minh: báo chí, không kèm tài liệu — nên đọc thận trọng
  • 📎 PDF: tài liệu gốc đính kèm (nghị quyết, báo cáo…)

<b>/tacdong &lt;mã&gt;</b> — tác động của tin, ví dụ <code>/tacdong FPT</code>
  • Giá thay đổi bao nhiêu sau mỗi tin quan trọng 120 ngày qua, đã trừ phần đi theo VN-Index
  • Loại tin đó (cùng mức: lợi nhuận tăng mạnh, cổ tức cao, nội bộ đăng ký mua…) trước đây thường kéo giá \
đi đâu, so với tin thông thường

<b>/bctc &lt;mã&gt;</b> — báo cáo tài chính, ví dụ <code>/bctc FPT</code>
  • Doanh thu, lợi nhuận 4 quý gần nhất, so với cùng kỳ năm trước
  • Tổng tài sản, nợ phải trả, vốn chủ sở hữu
  • ROE, biên lợi nhuận, P/E, P/B… kèm cách hiểu từng chỉ số

<b>/kythuat &lt;mã&gt;</b> — chỉ báo kỹ thuật, ví dụ <code>/kythuat FPT</code>
  • Xu hướng theo đường trung bình MA20, MA50, MA200
  • RSI, MACD, dải Bollinger — diễn giải bằng lời
  • Mức dao động mỗi phiên quy ra tiền, thanh khoản

<b>/giaithich &lt;thuật ngữ&gt;</b> — ví dụ <code>/giaithich RSI</code>, <code>/giaithich gia tran</code>
  • Gõ /giaithich để xem toàn bộ danh sách
  • Nút 📖 dưới tin nhắn /bctc, /kythuat giải thích các thuật ngữ trong tin

<b>Giải thích nhanh</b>
• <b>Giá đã điều chỉnh</b>: khi công ty chia cổ tức hoặc tách cổ phiếu, giá quá khứ \
được tính lại để so sánh công bằng với giá hiện tại.
• <b>Khối lượng</b>: số cổ phiếu được mua bán trong phiên. Cao hơn bình thường nghĩa là \
nhiều người quan tâm hơn.
• <b>Nến xanh/đỏ</b>: phiên đóng cửa cao hơn/thấp hơn giá mở cửa.

Dữ liệu gồm mọi cổ phiếu đang niêm yết trên HOSE, HNX và UPCOM.

{wording.DISCLAIMER}"""


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(START_TEXT, parse_mode=ParseMode.HTML)


async def help_(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(HELP_TEXT, parse_mode=ParseMode.HTML)
