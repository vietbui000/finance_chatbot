"""Từ điển thuật ngữ cho người mới — dùng cho /giaithich và nút “Giải thích thuật ngữ”.

Tra cứu không phân biệt hoa thường, dấu tiếng Việt, khoảng trắng và ký tự đặc biệt:
"P/E", "pe", "giá trần", "gia tran" đều tìm được.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class Term:
    key: str  # mã ngắn, duy nhất — dùng trong callback_data của nút
    title: str
    category: str
    text: str
    aliases: tuple[str, ...] = ()


BASICS, TECH, FIN = "Giao dịch cơ bản", "Phân tích kỹ thuật", "Báo cáo tài chính"

TERMS: list[Term] = [
    # ---------- Giao dịch cơ bản ----------
    Term(
        "cophieu",
        "Cổ phiếu",
        BASICS,
        "Giấy chứng nhận bạn sở hữu một phần nhỏ của công ty. Công ty làm ăn tốt thì giá cổ phiếu "
        "thường tăng và có thể được chia cổ tức; làm ăn kém thì giá có thể giảm, kể cả mất phần lớn giá trị.",
        ("co phieu", "stock", "share"),
    ),
    Term(
        "mack",
        "Mã chứng khoán",
        BASICS,
        "Ký hiệu 3 chữ cái đại diện cho một công ty trên sàn, ví dụ FPT, VCB, HPG. "
        "Dùng mã này với các lệnh của bot: /gia FPT, /bctc FPT.",
        ("ma chung khoan", "ma co phieu", "ticker"),
    ),
    Term(
        "san",
        "Sàn HOSE, HNX, UPCOM",
        BASICS,
        "Ba nơi niêm yết cổ phiếu ở Việt Nam. HOSE (TP.HCM) dành cho công ty lớn, điều kiện chặt nhất; "
        "HNX (Hà Nội) cho công ty vừa; UPCOM cho công ty đại chúng chưa niêm yết, điều kiện lỏng nhất "
        "nên rủi ro thường cao hơn.",
        ("hose", "hnx", "upcom", "san giao dich"),
    ),
    Term(
        "vnindex",
        "VN-Index",
        BASICS,
        "Chỉ số chung của toàn bộ cổ phiếu trên sàn HOSE, tính theo vốn hoá. "
        "VN-Index tăng nghĩa là nhìn chung giá cổ phiếu trên HOSE tăng, nhưng từng mã vẫn có thể giảm.",
        ("vn index", "chi so"),
    ),
    Term(
        "vn30",
        "VN30",
        BASICS,
        "Rổ 30 cổ phiếu vốn hoá lớn và giao dịch nhiều nhất trên HOSE, được xem xét lại 2 lần mỗi năm. "
        "Thường là các công ty đầu ngành, giá ít biến động thất thường hơn mã nhỏ.",
        ("vn 30",),
    ),
    Term(
        "bluechip",
        "Cổ phiếu blue-chip",
        BASICS,
        "Cổ phiếu của công ty lớn, lâu năm, tình hình tài chính ổn định (thường nằm trong VN30). "
        "Ổn định hơn không có nghĩa là không thể giảm giá.",
        ("blue chip", "co phieu von hoa lon"),
    ),
    Term(
        "penny",
        "Cổ phiếu penny",
        BASICS,
        "Cổ phiếu giá thấp (thường dưới 10.000 đ), của công ty nhỏ. Giá dễ bị đẩy lên xuống mạnh, "
        "thông tin ít, rủi ro mất vốn cao. Người mới nên tìm hiểu kỹ trước khi quan tâm tới nhóm này.",
        ("co phieu penny", "dau co", "co phieu dau co"),
    ),
    Term(
        "etf",
        "Quỹ ETF",
        BASICS,
        "Quỹ mô phỏng một chỉ số (ví dụ VN30), giao dịch trên sàn như một cổ phiếu. "
        "Sở hữu 1 chứng chỉ quỹ giống như sở hữu một phần nhỏ của cả rổ cổ phiếu — tự đa dạng hoá.",
        ("quy etf", "chung chi quy"),
    ),
    Term(
        "phien",
        "Phiên giao dịch",
        BASICS,
        "Một ngày giao dịch, từ thứ Hai đến thứ Sáu trừ ngày lễ. Trên HOSE: 9:00–11:30 và 13:00–14:45, "
        "gồm ATO lúc mở cửa, khớp lệnh liên tục, và ATC lúc đóng cửa.",
        ("phien giao dich", "gio giao dich"),
    ),
    Term(
        "ato_atc",
        "ATO và ATC",
        BASICS,
        "Hai đợt khớp lệnh định kỳ: ATO (9:00–9:15, chỉ trên HOSE) xác định giá mở cửa; "
        "ATC (14:30–14:45, HOSE và HNX) xác định giá đóng cửa. Trong đợt này mọi lệnh được gom lại "
        "và khớp ở một mức giá chung.",
        ("ato", "atc"),
    ),
    Term(
        "thamchieu",
        "Giá tham chiếu",
        BASICS,
        "Mốc để tính giá trần, giá sàn và % tăng giảm trong ngày. Trên HOSE, HNX là giá đóng cửa phiên trước; "
        "trên UPCOM là giá bình quân phiên trước.",
        ("gia tham chieu", "tham chieu"),
    ),
    Term(
        "tran",
        "Giá trần",
        BASICS,
        "Giá cao nhất được phép đặt trong phiên = giá tham chiếu + biên độ. "
        "Cổ phiếu “tăng trần” nghĩa là đã tăng hết mức cho phép trong ngày.",
        ("gia tran", "tang tran", "ceiling"),
    ),
    Term(
        "san_gia",
        "Giá sàn",
        BASICS,
        "Giá thấp nhất được phép đặt trong phiên = giá tham chiếu − biên độ. "
        "“Giảm sàn” nghĩa là đã giảm hết mức cho phép; khi đó có thể có rất nhiều người muốn bán mà không khớp được.",
        ("gia san", "giam san", "floor"),
    ),
    Term(
        "biendo",
        "Biên độ dao động",
        BASICS,
        "Mức tăng/giảm tối đa trong một phiên so với giá tham chiếu: HOSE ±7%, HNX ±10%, UPCOM ±15%. "
        "Phiên đầu tiên lên sàn biên độ rộng hơn (HOSE ±20%, HNX ±30%, UPCOM ±40%).",
        ("bien do", "bien do dao dong"),
    ),
    Term(
        "lo",
        "Lô chẵn, lô lẻ",
        BASICS,
        "Lô chẵn là bội số của 100 cổ phiếu, khớp trên bảng giá chính. Lô lẻ là 1–99 cổ phiếu, "
        "khớp ở bảng riêng, thường kém thanh khoản và giá kém hơn một chút.",
        ("lo chan", "lo le"),
    ),
    Term(
        "t2",
        "T+2",
        BASICS,
        "Thời gian thanh toán: cổ phiếu khớp lệnh hôm nay (ngày T) về tài khoản vào chiều ngày làm việc "
        "thứ 2 sau đó (T+2), từ lúc đó mới bán được. Vì vậy không thể mua và bán cùng một mã trong cùng ngày.",
        ("t 2", "t+2", "thanh toan t+2"),
    ),
    Term(
        "khoiluong",
        "Khối lượng giao dịch",
        BASICS,
        "Số cổ phiếu được mua bán trong phiên. Khối lượng cao hơn bình thường nghĩa là nhiều người đang "
        "quan tâm tới mã đó — thường đi kèm tin tức hoặc biến động giá mạnh.",
        ("khoi luong", "volume", "kl"),
    ),
    Term(
        "gtgd",
        "Giá trị giao dịch",
        BASICS,
        "Tổng số tiền được mua bán trong phiên = khối lượng × giá. Thước đo thanh khoản dễ hiểu nhất.",
        ("gia tri giao dich", "gtgd", "value"),
    ),
    Term(
        "thanhkhoan",
        "Thanh khoản",
        BASICS,
        "Mức độ dễ mua bán một cổ phiếu mà không làm giá thay đổi nhiều. Mã có giá trị giao dịch dưới "
        "vài tỷ đồng mỗi phiên là thanh khoản thấp: khi cần bán gấp có thể phải chấp nhận giá thấp hơn nhiều.",
        ("thanh khoan", "liquidity"),
    ),
    Term(
        "vonhoa",
        "Vốn hoá thị trường",
        BASICS,
        "Tổng giá trị công ty trên sàn = giá cổ phiếu × số cổ phiếu đang lưu hành. "
        "Ví dụ 100 triệu cổ phiếu × 50.000 đ = 5.000 tỷ đồng.",
        ("von hoa", "market cap"),
    ),
    Term(
        "khoingoai",
        "Khối ngoại",
        BASICS,
        "Nhà đầu tư nước ngoài. Mỗi công ty có giới hạn tỷ lệ sở hữu nước ngoài (“room ngoại”). "
        "Dòng tiền khối ngoại mua/bán ròng thường được theo dõi như một chỉ báo tâm lý.",
        ("khoi ngoai", "nha dau tu nuoc ngoai", "room ngoai"),
    ),
    Term(
        "cotuc",
        "Cổ tức",
        BASICS,
        "Phần lợi nhuận công ty chia cho cổ đông, bằng tiền hoặc bằng cổ phiếu. Ví dụ cổ tức tiền 10% "
        "nghĩa là 1.000 đ mỗi cổ phiếu (tính trên mệnh giá 10.000 đ), không phải 10% giá thị trường.",
        ("co tuc", "dividend"),
    ),
    Term(
        "gdkhq",
        "Ngày GDKHQ",
        BASICS,
        "Ngày giao dịch không hưởng quyền: từ ngày này, người sở hữu cổ phiếu mới sẽ không được nhận cổ tức "
        "hay quyền mua đợt đó. Giá tham chiếu hôm đó được điều chỉnh giảm tương ứng — giá giảm không phải do bán tháo.",
        ("gdkhq", "ngay khong huong quyen", "khong huong quyen"),
    ),
    Term(
        "dieuchinh",
        "Giá điều chỉnh",
        BASICS,
        "Khi công ty chia cổ tức hoặc phát hành thêm cổ phiếu, giá trong quá khứ được tính lại để so sánh "
        "công bằng với giá hiện tại. Biểu đồ và chỉ báo của bot đều dùng giá đã điều chỉnh.",
        ("gia dieu chinh", "adjusted price"),
    ),
    Term(
        "margin",
        "Margin (ký quỹ)",
        BASICS,
        "Vay tiền công ty chứng khoán để giao dịch, cổ phiếu làm tài sản đảm bảo. Lãi và lỗ đều được nhân lên; "
        "khi giá giảm mạnh có thể bị “call margin” — buộc nộp thêm tiền hoặc bị bán cổ phiếu.",
        ("ky quy", "call margin", "vay margin"),
    ),
    Term(
        "catlo",
        "Cắt lỗ",
        BASICS,
        "Đặt trước một mức lỗ tối đa chấp nhận được và thoát khỏi vị thế khi giá chạm mức đó, "
        "để một khoản lỗ nhỏ không trở thành khoản lỗ lớn.",
        ("cat lo", "stop loss"),
    ),
    Term(
        "dadanghoa",
        "Đa dạng hoá",
        BASICS,
        "Chia vốn vào nhiều mã, nhiều ngành khác nhau để một mã giảm mạnh không ảnh hưởng quá lớn tới toàn bộ tài sản.",
        ("da dang hoa", "diversification"),
    ),
    # ---------- Phân tích kỹ thuật ----------
    Term(
        "nen",
        "Biểu đồ nến",
        TECH,
        "Mỗi cây nến là một phiên: thân nến nối giá mở cửa và đóng cửa, râu nến chỉ giá cao nhất và thấp nhất. "
        "Nến xanh: đóng cửa cao hơn mở cửa; nến đỏ: ngược lại.",
        ("bieu do nen", "candlestick", "nen nhat"),
    ),
    Term(
        "xuhuong",
        "Xu hướng",
        TECH,
        "Hướng đi chính của giá trong một khoảng thời gian: tăng (đáy sau cao hơn đáy trước), giảm, "
        "hoặc đi ngang. Bot xác định xu hướng bằng vị trí giá so với các đường trung bình MA20, MA50, MA200.",
        ("xu huong", "trend"),
    ),
    Term(
        "ma",
        "Đường trung bình (MA)",
        TECH,
        "Giá đóng cửa trung bình của N phiên gần nhất, vẽ thành đường để làm mượt biến động. "
        "MA20 ~ 1 tháng, MA50 ~ 1 quý, MA200 ~ 1 năm. Giá nằm trên MA thường được xem là xu hướng tăng ở khung đó.",
        ("ma20", "ma50", "ma200", "duong trung binh", "moving average", "sma"),
    ),
    Term(
        "giaocat",
        "Giao cắt vàng, giao cắt tử thần",
        TECH,
        "Giao cắt vàng: MA50 cắt lên trên MA200 — thường xem là dấu hiệu xu hướng dài hạn chuyển sang tăng. "
        "Giao cắt tử thần: MA50 cắt xuống dưới MA200. Cả hai đều xuất hiện muộn và có nhiều lần báo sai.",
        ("giao cat vang", "giao cat tu than", "golden cross", "death cross"),
    ),
    Term(
        "rsi",
        "RSI",
        TECH,
        "Chỉ số sức mạnh tương đối, từ 0 đến 100, đo tốc độ tăng/giảm của giá trong 14 phiên. "
        "Trên 70: “quá mua” — giá tăng nhanh liên tục; dưới 30: “quá bán”. Trong xu hướng mạnh, "
        "RSI có thể ở vùng này rất lâu.",
        ("chi so suc manh tuong doi", "relative strength index"),
    ),
    Term(
        "quamua",
        "Quá mua, quá bán",
        TECH,
        "Trạng thái giá tăng (hoặc giảm) quá nhanh trong thời gian ngắn, thường đo bằng RSI trên 70 (dưới 30). "
        "Không có nghĩa giá sẽ đảo chiều ngay — chỉ là đà đi đang rất mạnh.",
        ("qua mua", "qua ban", "overbought", "oversold"),
    ),
    Term(
        "macd",
        "MACD",
        TECH,
        "Hiệu số giữa đường trung bình nhanh (12 phiên) và chậm (26 phiên), so với đường tín hiệu (9 phiên). "
        "MACD trên đường tín hiệu: đà tăng chiếm ưu thế; dưới: đà giảm. "
        "Khoảng cách nới rộng nghĩa là đà đang mạnh lên.",
        ("duong tin hieu", "moving average convergence divergence"),
    ),
    Term(
        "bollinger",
        "Dải Bollinger",
        TECH,
        "Hai đường bao quanh MA20, cách MA20 hai lần độ lệch chuẩn. Khoảng 95% thời gian giá nằm trong dải. "
        "Dải hẹp lại: giá đang tích luỹ; giá vượt khỏi dải: biến động mạnh bất thường.",
        ("dai bollinger", "bollinger bands", "bb"),
    ),
    Term(
        "atr",
        "ATR",
        TECH,
        "Biên độ dao động thực trung bình 14 phiên — giá thường lên xuống bao nhiêu mỗi phiên. "
        "ATR 2% nghĩa là với 10 triệu đồng cổ phiếu, mỗi phiên giá trị thường thay đổi khoảng ±200 nghìn.",
        ("average true range", "bien do dao dong thuc"),
    ),
    Term(
        "var",
        "Mức lỗ trong tháng xấu (VaR)",
        TECH,
        "Value at Risk 95% 1 tháng: trong 20 tháng thì khoảng 1 tháng giá giảm nhiều hơn mức này (tính từ 3 năm "
        "lịch sử). VaR −15% nghĩa là 10 triệu đồng, trong một tháng xấu có thể còn khoảng 8,5 triệu. "
        "Đây là mức thường gặp, không phải mức tệ nhất: khi thị trường sập (như 2022) thua lỗ có thể lớn hơn.",
        ("value at risk", "muc lo", "thang xau"),
    ),
    Term(
        "dauhieu",
        "Dấu hiệu thống kê",
        TECH,
        "Bot xếp các mã đủ thanh khoản (≥ 5 tỷ/phiên) thành 5 nhóm theo một chỉ số (dao động, khoảng cách tới đỉnh "
        "52 tuần, E/P…) rồi đo lợi suất tháng sau của từng nhóm trên hơn 10 năm dữ liệu. Chỉ những chỉ số mà nhóm "
        "20% xấu nhất kém rõ rệt và ổn định qua các năm mới được dùng. Đây là trung bình của cả nhóm: một mã riêng lẻ "
        "vẫn có thể tăng mạnh, và quá khứ không bảo đảm tương lai.",
        ("dau hieu thong ke", "thong ke", "nhom 20%"),
    ),
    Term(
        "tacdong",
        "Tác động của tin",
        TECH,
        "Giá thay đổi bao nhiêu trong vài phiên sau khi có tin, sau khi trừ phần cổ phiếu đi theo thị trường chung "
        "(VN-Index, tính theo beta của mã). Ví dụ VN-Index giảm 2%, mã có beta 1 giảm 1% → tác động +1%. Bot so "
        "mỗi tin với hàng trăm tin cùng loại, cùng mức từ 2015, và so với tin thông thường (thông báo hành chính), "
        "vì cổ phiếu vừa và nhỏ hay kém VN-Index nên tin bình thường cũng có trung bình hơi âm. Trung bình nhóm "
        "không nói trước được lần này: cùng loại tin, giá từng lần có thể đi ngược nhau.",
        ("tac dong", "tac dong tin", "car", "event study", "phan ung gia"),
    ),
    Term(
        "xephang",
        "Điểm xếp hạng (thử nghiệm)",
        TECH,
        "Điểm 0–100 của /xephang: trung bình thứ hạng của mã theo hai yếu tố đã kiểm chứng trên dữ liệu từ 2013 — "
        "dao động thấp và giá gần đỉnh 52 tuần — trong nhóm mã đủ thanh khoản (≥ 5 tỷ/phiên). Điểm 90 nghĩa là mã "
        "đứng trên khoảng 90% số mã theo hai tiêu chí này. Bảng chưa xét kết quả kinh doanh, tin tức hay định giá; "
        "nhóm điểm cao trong quá khứ có lợi suất tốt hơn trung bình, nhưng từng mã vẫn có thể giảm.",
        ("diem xep hang", "xep hang", "diem tong hop", "ranking"),
    ),
    Term(
        "beta",
        "Beta",
        TECH,
        "Mức cổ phiếu lên xuống so với VN-Index trong 1 năm qua. Beta 1,5: khi VN-Index giảm 10%, mã này thường "
        "giảm khoảng 15%; beta 0,5: thường chỉ giảm khoảng 5%. Beta thấp không có nghĩa là an toàn — mã vẫn có thể "
        "giảm vì chuyện riêng của công ty.",
        ("he so beta",),
    ),
    Term(
        "sutgiam",
        "Sụt giảm từ đỉnh (drawdown)",
        TECH,
        "Giá đã giảm bao nhiêu % từ mức cao nhất trước đó xuống đáy. Sụt giảm lớn nhất 1 năm −40% nghĩa là người "
        "mua ở đỉnh từng lỗ 40% — cần tăng 67% mới hoà vốn.",
        ("drawdown", "max drawdown", "sut giam lon nhat"),
    ),
    Term(
        "tuongquan",
        "Tương quan",
        TECH,
        "Mức hai cổ phiếu lên xuống cùng nhau, từ −1 đến 1. Gần 1: hầu như cùng tăng cùng giảm; gần 0: không liên "
        "quan; âm: thường ngược chiều. Danh mục toàn mã tương quan cao thì khi thị trường xấu, các mã cùng giảm.",
        ("correlation", "tuong quan", "he so tuong quan"),
    ),
    Term(
        "vithe",
        "Cỡ vị thế",
        TECH,
        "Số tiền đặt vào một mã so với tổng vốn. Một cách tính phổ biến: tỉ trọng tối đa = % vốn chấp nhận mất ÷ % "
        "cắt lỗ. Ví dụ chấp nhận mất 2% vốn, cắt lỗ ở −7% → tối đa khoảng 28% vốn cho mã đó. Đây là công thức "
        "quản lý rủi ro, không phải gợi ý đầu tư.",
        ("position size", "co vi the", "ti trong", "cat lo", "stop loss"),
    ),
    Term(
        "dorong",
        "Độ rộng thị trường",
        TECH,
        "Tỉ lệ cổ phiếu đang trên đường trung bình 50 phiên (MA50). Trên 60%: đa số mã khoẻ; dưới 40%: đa số mã "
        "yếu. VN-Index tăng nhưng độ rộng thấp nghĩa là chỉ vài mã lớn kéo chỉ số.",
        ("breadth", "do rong", "market breadth"),
    ),
    Term(
        "hotro",
        "Hỗ trợ, kháng cự",
        TECH,
        "Hỗ trợ: vùng giá mà trước đây giá thường ngừng giảm; kháng cự: vùng giá thường ngừng tăng. "
        "Đây là vùng tham khảo từ lịch sử, giá hoàn toàn có thể xuyên qua.",
        ("ho tro", "khang cu", "support", "resistance"),
    ),
    Term(
        "dongluong",
        "Động lượng (momentum)",
        TECH,
        "Tốc độ và sức mạnh của chuyển động giá gần đây. Đo bằng RSI, MACD, hoặc % thay đổi giá 1–3 tháng.",
        ("dong luong", "momentum"),
    ),
    # ---------- Báo cáo tài chính ----------
    Term(
        "bctc",
        "Báo cáo tài chính (BCTC)",
        FIN,
        "Bộ báo cáo công ty công bố mỗi quý và mỗi năm: kết quả kinh doanh (doanh thu, lợi nhuận), "
        "bảng cân đối (tài sản, nợ, vốn), lưu chuyển tiền tệ. BCTC năm được kiểm toán độc lập.",
        ("bao cao tai chinh", "financial statement"),
    ),
    Term(
        "doanhthu",
        "Doanh thu thuần",
        FIN,
        "Tổng tiền bán hàng và dịch vụ sau khi trừ chiết khấu, hàng bị trả lại. "
        "Với ngân hàng, bot dùng “tổng thu nhập hoạt động” thay cho doanh thu.",
        ("doanh thu", "doanh thu thuan", "revenue", "tong thu nhap hoat dong"),
    ),
    Term(
        "lnst",
        "Lợi nhuận sau thuế (LNST)",
        FIN,
        "Phần lãi còn lại sau khi trừ mọi chi phí và thuế. “LNST cổ đông công ty mẹ” là phần thuộc về "
        "cổ đông của chính công ty niêm yết (đã trừ phần của cổ đông thiểu số ở công ty con) — bot dùng con số này.",
        ("loi nhuan", "loi nhuan sau thue", "lnst", "lnst cong ty me", "net profit"),
    ),
    Term(
        "eps",
        "EPS",
        FIN,
        "Lợi nhuận trên mỗi cổ phiếu = LNST cổ đông công ty mẹ ÷ số cổ phiếu đang lưu hành. "
        "Ví dụ EPS 5.000 đ nghĩa là mỗi cổ phiếu “tạo ra” 5.000 đ lợi nhuận mỗi năm.",
        ("loi nhuan tren co phieu", "earnings per share"),
    ),
    Term(
        "pe",
        "P/E",
        FIN,
        "Giá cổ phiếu ÷ EPS — nhà đầu tư đang trả bao nhiêu đồng cho 1 đồng lợi nhuận mỗi năm. "
        "P/E 10 nghĩa là giá bằng 10 năm lợi nhuận hiện tại. P/E cao thường do thị trường kỳ vọng "
        "lợi nhuận tăng nhanh; nên so với công ty cùng ngành.",
        ("p/e", "p e", "price to earnings"),
    ),
    Term(
        "pb",
        "P/B",
        FIN,
        "Giá trị công ty trên sàn ÷ vốn chủ sở hữu (giá trị sổ sách). P/B 1 nghĩa là thị trường định giá "
        "đúng bằng sổ sách; thường dùng nhiều cho ngân hàng, chứng khoán.",
        ("p/b", "p b", "price to book"),
    ),
    Term(
        "roe",
        "ROE",
        FIN,
        "Lợi nhuận sau thuế ÷ vốn chủ sở hữu, tính cho 1 năm. ROE 20% nghĩa là mỗi 100 đ vốn của cổ đông "
        "tạo ra 20 đ lợi nhuận mỗi năm. ROE cao bền vững qua nhiều năm là dấu hiệu công ty dùng vốn hiệu quả.",
        ("return on equity", "ty suat loi nhuan tren von chu"),
    ),
    Term(
        "roa",
        "ROA",
        FIN,
        "Lợi nhuận sau thuế ÷ tổng tài sản. Cho biết công ty dùng toàn bộ tài sản (cả phần đi vay) hiệu quả ra sao. "
        "Ngân hàng thường có ROA thấp (1–2%) vì tài sản rất lớn so với vốn.",
        ("return on assets", "ty suat loi nhuan tren tai san"),
    ),
    Term(
        "biengop",
        "Biên lợi nhuận gộp",
        FIN,
        "(Doanh thu − giá vốn) ÷ doanh thu. Biên gộp 30% nghĩa là mỗi 100 đ doanh thu còn 30 đ sau khi trừ "
        "chi phí làm ra sản phẩm. Biên cao thường cho thấy lợi thế cạnh tranh hoặc sản phẩm khác biệt.",
        ("bien loi nhuan gop", "bien gop", "gross margin"),
    ),
    Term(
        "bienrong",
        "Biên lợi nhuận ròng",
        FIN,
        "LNST ÷ doanh thu — mỗi 100 đ doanh thu còn lại bao nhiêu đồng lợi nhuận sau mọi chi phí và thuế.",
        ("bien loi nhuan rong", "bien rong", "net margin"),
    ),
    Term(
        "vcsh",
        "Vốn chủ sở hữu",
        FIN,
        "Phần tài sản thực sự thuộc về cổ đông = tổng tài sản − nợ phải trả. "
        "Gồm vốn góp và lợi nhuận giữ lại qua các năm.",
        ("von chu so huu", "von chu", "equity"),
    ),
    Term(
        "tongtaisan",
        "Tổng tài sản",
        FIN,
        "Mọi thứ công ty sở hữu (tiền, hàng tồn kho, nhà xưởng, khoản cho vay…). "
        "Luôn bằng tổng nguồn vốn = nợ phải trả + vốn chủ sở hữu.",
        ("tong tai san", "total assets", "tong nguon von"),
    ),
    Term(
        "no_vcsh",
        "Nợ / Vốn chủ sở hữu",
        FIN,
        "Nợ phải trả ÷ vốn chủ sở hữu — mức độ dùng tiền vay. Trên 2 lần với doanh nghiệp thường là khá cao; "
        "ngân hàng thường 8–12 lần vì huy động tiền gửi là bản chất kinh doanh.",
        ("no tren von chu", "no/vcsh", "d/e", "debt to equity", "don bay"),
    ),
    Term(
        "ttm",
        "4 quý gần nhất (TTM)",
        FIN,
        "Cộng số liệu 4 quý liên tiếp gần nhất để có con số “1 năm” luôn cập nhật, "
        "không phải chờ hết năm tài chính. P/E, ROE trong bot đều tính theo 4 quý gần nhất.",
        ("ttm", "4 quy gan nhat", "trailing twelve months"),
    ),
    Term(
        "yoy",
        "So với cùng kỳ",
        FIN,
        "So sánh với cùng quý năm trước (ví dụ Q3/2026 với Q3/2025), để loại bỏ yếu tố mùa vụ — "
        "nhiều ngành có quý cao điểm và quý thấp điểm cố định.",
        ("cung ky", "so voi cung ky", "yoy"),
    ),
    Term(
        "nim",
        "NIM (ngân hàng)",
        FIN,
        "Biên lãi ròng: chênh lệch giữa lãi suất cho vay và lãi suất huy động, tính trên tài sản sinh lãi. "
        "NIM 3% nghĩa là ngân hàng kiếm ròng khoảng 3 đ trên mỗi 100 đ cho vay và đầu tư mỗi năm.",
        ("bien lai rong", "net interest margin"),
    ),
    Term(
        "noxau",
        "Nợ xấu (ngân hàng)",
        FIN,
        "Khoản cho vay quá hạn trên 90 ngày hoặc khó thu hồi (nợ nhóm 3–5), tính theo % tổng dư nợ. "
        "Dưới 2% thường được xem là an toàn; nợ xấu tăng nhanh là tín hiệu rủi ro.",
        ("no xau", "npl", "ty le no xau"),
    ),
    Term(
        "casa",
        "CASA (ngân hàng)",
        FIN,
        "Tỷ lệ tiền gửi không kỳ hạn trên tổng tiền gửi. Ngân hàng trả lãi gần như bằng 0 cho loại tiền này, "
        "nên CASA cao giúp chi phí vốn thấp và biên lãi cao hơn.",
        ("tien gui khong ky han",),
    ),
    Term(
        "kiemtoan",
        "BCTC kiểm toán",
        FIN,
        "BCTC năm (và bán niên) được công ty kiểm toán độc lập kiểm tra. Số liệu sau kiểm toán đôi khi khác "
        "số công ty tự lập — chênh lệch lớn là điều cần chú ý.",
        ("kiem toan", "bao cao kiem toan", "y kien kiem toan"),
    ),
]

_BY_KEY = {t.key: t for t in TERMS}


def normalize(s: str) -> str:
    """Bỏ dấu, chữ thường, chỉ giữ chữ và số: "Giá trần" → "giatran", "P/E" → "pe"."""
    s = s.replace("đ", "d").replace("Đ", "D")
    s = unicodedata.normalize("NFD", s)
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9+]", "", s.lower())


def _index() -> dict[str, Term]:
    idx: dict[str, Term] = {}
    for t in TERMS:
        for name in (t.title, t.key, *t.aliases):
            idx.setdefault(normalize(name), t)
    return idx


_INDEX = _index()


def get(key: str) -> Term | None:
    return _BY_KEY.get(key)


def lookup(query: str) -> Term | None:
    q = normalize(query)
    if not q:
        return None
    if q in _INDEX:
        return _INDEX[q]
    # "tỷ lệ nợ xấu là gì" → bỏ phần thừa hay gặp
    for junk in ("lagivay", "lagi", "nghiala"):
        q2 = q.replace(junk, "")
        if q2 and q2 in _INDEX:
            return _INDEX[q2]
    return None


def suggest(query: str, n: int = 3) -> list[Term]:
    q = normalize(query)
    names = difflib.get_close_matches(q, list(_INDEX), n=n * 3, cutoff=0.6)
    out: list[Term] = []
    for name in names:
        t = _INDEX[name]
        if t not in out:
            out.append(t)
    return out[:n]


def by_category() -> dict[str, list[Term]]:
    out: dict[str, list[Term]] = {}
    for t in TERMS:
        out.setdefault(t.category, []).append(t)
    return out
