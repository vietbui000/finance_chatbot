import pandas as pd
import pytest

from pipelines import news_types as NT


def test_fold_strips_accents_case_and_punctuation():
    assert NT.fold("Đại hội ĐHĐCĐ: Thông báo!") == "dai hoi dhdcd thong bao"
    assert NT.fold(None) == ""


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("FPT: Báo cáo tài chính quý 3/2026", "earnings"),
        ("TYA báo lãi 65 tỷ đồng, thực hiện 72% kế hoạch năm", "earnings"),
        ("Thiên Long đặt kế hoạch lợi nhuận 2020 giảm 37%", "guidance"),
        ("CKD: Thông báo về việc chi trả cổ tức năm 2023", "dividend_cash"),
        ("DIG: Thông báo kết quả phát hành cổ phiếu để trả cổ tức năm 2024", "dividend_stock"),
        ("VIB: Đăng ký bán 24.154.140 cổ phiếu quỹ", "buyback"),
        ("PMW: Phạm Tấn Luận - Ủy viên HĐQT, Giám đốc - đã mua 10.000 CP", "insider_trade"),
        ("HVA: Ngô Thị Thảo- Người được ủy quyền công bố thông tin - đăng ký bán 83.421 CP", "insider_trade"),
        ("PAN: Nghị quyết HĐQT về giao dịch với các bên có liên quan", "contract"),
        ("PTI thông qua kế hoạch tăng vốn điều lệ lên gần 1.206 tỷ", "issuance"),
        ("Tân Tạo (ITA) đã thoái toàn bộ vốn khỏi chủ đầu tư dự án", "mna"),
        ("DVC: Quyết định về việc xử phạt vi phạm hành chính về thuế", "penalty"),
        ("SZL: Thông báo nhận được quyết định của Tòa án nhân dân huyện Long Thành", "legal"),
        ("ICI: Giải trình nguyên nhân cổ phiếu bị cảnh báo và phương án khắc phục", "trading_status"),
        ("DNE: Ý kiến ngoại trừ của kiểm toán báo cáo tài chính 2021", "audit_qualified"),
        ("TYA: Thông báo tài liệu họp ĐHĐCĐ thường niên năm 2025", "agm"),
        ("KDH: Thông báo thay đổi nhân sự - Bổ nhiệm lại Tổng Giám đốc", "personnel"),
        ("HNX: Quyết định chấp thuận đăng ký giao dịch cổ phiếu của CTCP The Golden Group", "listing"),
        ("DRG: Nghị quyết Hội đồng quản trị", "board"),
        # Hành chính: cụm cụ thể thắng cụm chung ("hợp đồng", "BCTC", "điều lệ")
        ("UIC: Thông báo ký hợp đồng kiểm toán BCTC 2026", "admin"),
        ("SBD: Đính chính Báo cáo tài chính quý 2/2026", "admin"),
        ("DQC: Giải trình chênh lệch LNST quý 1/2022 so với cùng kỳ năm trước", "admin"),
        ("TCK: Phụ lục bổ sung Điều lệ công ty", "admin"),
        ("Thông báo phát hành chứng quyền có bảo đảm Chứng quyền.VHM.KIS.M.CA.T.10", "warrant"),
        # Khớp nguyên từ: "ý kiến" không phải "kiện", "bao gồm" không phải mua gom
        ("XYZ: Thông báo lấy ý kiến cổ đông bằng văn bản", "agm"),
    ],
)
def test_classify_titles(title, expected):
    assert NT.classify(title)[0] == expected


def test_blank_title_is_auto_and_category_is_fallback():
    assert NT.classify("", "tsig9") == ("auto", "auto")
    assert NT.classify("   ", None) == ("auto", "auto")
    assert NT.classify("ABC: Thông báo", "div") == ("dividend_cash", "important")
    assert NT.classify("ABC: Thông báo", "khong-co") == ("other", "medium")


def test_groups_map_to_pdf_action():
    assert NT.pdf_action(NT.classify("FPT: Báo cáo tài chính quý 3/2026")[1]) == "download"
    assert NT.pdf_action(NT.classify("DRG: Nghị quyết Hội đồng quản trị")[1]) == "link"
    assert NT.pdf_action(NT.classify("SBD: Báo cáo quản trị công ty năm 2025")[1]) == "none"
    assert NT.pdf_action("auto") == "none"


def test_annotate_adds_columns_and_handles_empty():
    df = pd.DataFrame({"title": ["FPT: Báo cáo tài chính năm 2025", ""], "category": ["eanno", "tsig1"]})
    out = NT.annotate(df)
    assert out["news_type"].tolist() == ["earnings", "auto"]
    assert out["news_group"].tolist() == ["important", "auto"]
    assert "news_type" not in df.columns  # không sửa bảng gốc
    empty = NT.annotate(pd.DataFrame({"title": [], "category": []}))
    assert {"news_type", "news_group"} <= set(empty.columns)


def test_parse_rejects_bad_config():
    ok = {"groups": {"important": "download", "medium": "link", "auto": "none"}}
    with pytest.raises(ValueError, match="hai nhóm"):
        NT.parse(
            ok
            | {
                "rules": [
                    {"type": "x", "group": "important", "keywords": ["a"]},
                    {"type": "x", "group": "medium", "keywords": ["b"]},
                ]
            }
        )
    with pytest.raises(ValueError, match="chưa khai báo"):
        NT.parse(ok | {"rules": [{"type": "x", "group": "important", "keywords": ["a"]}], "categories": {"c": "y"}})
    with pytest.raises(ValueError, match="cách xử lý PDF"):
        NT.parse(
            {"groups": {"medium": "link", "auto": "none"}, "rules": [{"type": "x", "group": "g", "keywords": ["a"]}]}
        )


def test_rule_order_first_match_wins():
    cfg = NT.parse(
        {
            "groups": {"important": "download", "admin": "none", "medium": "link", "auto": "none"},
            "rules": [
                {"type": "admin", "group": "admin", "keywords": ["hợp đồng kiểm toán"]},
                {"type": "contract", "group": "important", "keywords": ["hợp đồng"]},
            ],
        }
    )
    assert NT.classify("Ký hợp đồng kiểm toán", config=cfg)[0] == "admin"
    assert NT.classify("Ký hợp đồng thi công", config=cfg)[0] == "contract"
