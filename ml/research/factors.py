"""Danh sách yếu tố cần kiểm chứng (ARCHITECTURE §9.2) — giả thuyết viết **trước** khi chạy.

Đợt 1 (08/12/2026): yếu tố từ giá và thanh khoản.
Đợt 2 (08/12/2026): định giá, chất lượng, bất ngờ lợi nhuận — từ BCTC quý theo ngày công bố
(`ml/research/fundamentals.py`), nghiên cứu từ FUND_START vì nguồn BCTC có từ 2018.
Đợt sau: khối ngoại (chưa có dữ liệu).
Không sửa yếu tố đã chạy: muốn thử biến thể thì thêm yếu tố mới với tên mới.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ml.research.engine import Ctx, Factor

MONTH, YEAR = 21, 252


def _past(ctx: Ctx, n: int, skip: int = 0) -> pd.DataFrame:
    return ctx.px.shift(skip) / ctx.px.shift(n) - 1


def _vol(ctx: Ctx, n: int) -> pd.DataFrame:
    return ctx.ret.rolling(n, min_periods=int(n * 0.8)).std()


def _beta(ctx: Ctx, n: int = YEAR) -> pd.DataFrame:
    m = ctx.index_close.pct_change()
    r = ctx.ret
    mr = r.mul(m, axis=0)
    mp = int(n * 0.8)
    cov = mr.rolling(n, min_periods=mp).mean() - r.rolling(n, min_periods=mp).mean().mul(
        m.rolling(n, min_periods=mp).mean(), axis=0
    )
    return cov.div(m.rolling(n, min_periods=mp).var(ddof=0), axis=0)


def _avg_value(ctx: Ctx, n: int) -> pd.DataFrame:
    return ctx.value.rolling(n, min_periods=n).mean()


FACTORS: tuple[Factor, ...] = (
    # ---- Đà giá ----
    Factor(
        "mom_12_1",
        "đà giá",
        "Mã tăng mạnh trong 12 tháng (bỏ tháng gần nhất) tiếp tục tăng hơn mã khác trong tháng sau — nhà đầu tư "
        "phản ứng chậm với thông tin. Trên thị trường nhiều nhà đầu tư cá nhân như Việt Nam, hiệu ứng có thể yếu hoặc "
        "đảo chiều khi thị trường sụp đổ.",
        1,
        lambda c: _past(c, YEAR, MONTH),
    ),
    Factor(
        "mom_6_1",
        "đà giá",
        "Như momentum 12-1 nhưng cửa sổ 6 tháng (bỏ tháng gần nhất): đà ngắn hơn có thể hợp với thị trường "
        "luân chuyển nhóm ngành nhanh.",
        1,
        lambda c: _past(c, 126, MONTH),
    ),
    Factor(
        "mom_3m",
        "đà giá",
        "Mã tăng mạnh trong 3 tháng gần nhất tiếp tục tăng hơn trong tháng sau (đà theo dòng tiền đầu cơ).",
        1,
        lambda c: _past(c, 63),
    ),
    Factor(
        "dist_52w_high",
        "đà giá",
        "Mã đang gần đỉnh 52 tuần tăng hơn mã xa đỉnh: nhà đầu tư neo vào mốc đỉnh cũ nên phản ứng chậm với tin tốt "
        "(George & Hwang 2004).",
        1,
        lambda c: c.px / c.px.rolling(YEAR, min_periods=200).max(),
    ),
    Factor(
        "rev_1w",
        "đảo chiều",
        "Mã tăng mạnh trong 1 tuần gần nhất tăng kém hơn trong tháng sau (đảo chiều ngắn hạn do phản ứng thái quá "
        "và áp lực thanh khoản).",
        -1,
        lambda c: _past(c, 5),
    ),
    Factor(
        "rev_1m",
        "đảo chiều",
        "Mã tăng mạnh trong 1 tháng gần nhất tăng kém hơn trong tháng sau (đảo chiều 1 tháng, Jegadeesh 1990).",
        -1,
        lambda c: _past(c, MONTH),
    ),
    # ---- Rủi ro ----
    Factor(
        "low_vol",
        "rủi ro",
        "Mã dao động thấp (độ lệch chuẩn lợi suất ngày 60 phiên) có lợi suất điều chỉnh theo rủi ro tốt hơn, và không "
        "kém về lợi suất tuyệt đối — nhà đầu tư cá nhân trả giá cao cho mã biến động mạnh như vé số.",
        -1,
        lambda c: _vol(c, 60),
    ),
    Factor(
        "low_beta",
        "rủi ro",
        "Mã beta thấp với VN-Index (252 phiên) không có lợi suất kém tương xứng so với mã beta cao "
        "(betting-against-beta): nhóm beta thấp sẽ có lợi suất bằng hoặc hơn nhóm beta cao.",
        -1,
        _beta,
    ),
    Factor(
        "max_ret_1m",
        "rủi ro",
        "Mã có phiên tăng lớn nhất trong tháng qua càng cao thì tháng sau càng kém (hiệu ứng vé số, Bali 2011); "
        "ở Việt Nam là các mã kịch trần liên tiếp do đầu cơ.",
        -1,
        lambda c: c.ret.rolling(MONTH, min_periods=15).max(),
    ),
    # ---- Thanh khoản ----
    Factor(
        "illiquidity",
        "thanh khoản",
        "Trong nhóm đủ thanh khoản, mã có GTGD trung bình 60 phiên thấp hơn được bù bằng lợi suất cao hơn "
        "(phần bù kém thanh khoản, Amihud 2002).",
        -1,
        lambda c: np.log(_avg_value(c, 60).where(lambda v: v > 0)),
    ),
    Factor(
        "value_surge",
        "thanh khoản",
        "Mã có GTGD 20 phiên tăng vọt so với 120 phiên trước đó đang được chú ý quá mức, tháng sau tăng kém hơn.",
        -1,
        lambda c: _avg_value(c, 20) / _avg_value(c, 120).where(lambda v: v > 0),
    ),
)

FUND_START = "2019-07-01"  # BCTC quý từ 2018 → TTM đủ 4 quý từ khoảng giữa 2019


def _pos(w: pd.DataFrame) -> pd.DataFrame:
    return w.where(w > 0)


def _general(ctx: Ctx, w: pd.DataFrame) -> pd.DataFrame:
    """Chỉ giữ doanh nghiệp thường (bỏ ngân hàng, chứng khoán, bảo hiểm — cấu trúc BCTC khác)."""
    ctype = ctx.fund.drop_duplicates("ticker", keep="last").set_index("ticker")["ctype"]
    out = w.copy()
    out.loc[:, [ctype.get(t) != "general" for t in w.columns]] = np.nan
    return out


def _ep(ctx: Ctx) -> pd.DataFrame:
    return ctx.fundamental("ttm_profit") / ctx.mcap


FUND_FACTORS: tuple[Factor, ...] = (
    # ---- Định giá ----
    Factor(
        "ep",
        "định giá",
        "Mã có E/P cao (LNST cổ đông mẹ 4 quý / vốn hoá; lỗ thì E/P âm, xếp cuối) có lợi suất tháng sau cao hơn — "
        "thị trường định giá quá thấp mã rẻ (phần bù giá trị). Ở Việt Nam có thể yếu vì mã rẻ thường là mã kém "
        "chất lượng hoặc thông tin kém minh bạch.",
        1,
        _ep,
        start=FUND_START,
    ),
    Factor(
        "bp",
        "định giá",
        "Mã có B/P cao (vốn chủ sở hữu / vốn hoá) có lợi suất tháng sau cao hơn (Fama-French HML). "
        "Vốn chủ âm thì B/P âm, xếp cuối.",
        1,
        lambda c: c.fundamental("equity") / c.mcap,
        start=FUND_START,
    ),
    Factor(
        "sp",
        "định giá",
        "Mã có doanh thu 4 quý / vốn hoá cao có lợi suất tháng sau cao hơn — doanh thu ít bị điều chỉnh kế toán "
        "hơn lợi nhuận nên tỷ lệ này ổn định hơn E/P.",
        1,
        lambda c: _pos(c.fundamental("ttm_revenue")) / c.mcap,
        start=FUND_START,
    ),
    Factor(
        "ep_sector",
        "định giá",
        "E/P so với trung vị ngành (rẻ so với các mã cùng ngành) dự báo lợi suất tốt hơn E/P thô, vì loại bỏ khác "
        "biệt định giá có lý do giữa các ngành (ngân hàng, bất động sản, công nghệ…).",
        1,
        lambda c: c.sector_relative(_ep(c)),
        start=FUND_START,
    ),
    # ---- Chất lượng ----
    Factor(
        "roe",
        "chất lượng",
        "Mã có ROE cao (LNST cổ đông mẹ 4 quý / vốn chủ TB 5 quý) có lợi suất tháng sau cao hơn — thị trường "
        "đánh giá thấp mức độ bền vững của lợi nhuận cao (yếu tố chất lượng/lợi nhuận).",
        1,
        lambda c: c.fundamental("ttm_profit") / _pos(c.fundamental("avg_equity")),
        start=FUND_START,
    ),
    Factor(
        "gross_margin",
        "chất lượng",
        "Doanh nghiệp thường có biên lợi nhuận gộp 4 quý cao (lợi thế cạnh tranh, sức định giá) có lợi suất tháng "
        "sau cao hơn (Novy-Marx 2013 dùng lợi nhuận gộp).",
        1,
        lambda c: _general(c, c.fundamental("ttm_gross") / _pos(c.fundamental("ttm_revenue"))),
        start=FUND_START,
    ),
    Factor(
        "low_leverage",
        "chất lượng",
        "Doanh nghiệp thường có vay nợ / vốn chủ thấp có lợi suất tháng sau cao hơn — nợ cao làm lợi nhuận dễ tổn "
        "thương khi lãi suất tăng (2022) và thị trường chưa chiết khấu đủ.",
        -1,
        lambda c: _general(c, c.fundamental("borrowings") / _pos(c.fundamental("equity"))),
        start=FUND_START,
    ),
    Factor(
        "earnings_stability",
        "chất lượng",
        "Mã có ROE quý ổn định (độ lệch chuẩn ROE quý 8 quý thấp) có lợi suất tháng sau cao hơn — lợi nhuận ổn "
        "định ít rủi ro bị bất ngờ xấu.",
        -1,
        lambda c: c.fundamental("roe_std8"),
        start=FUND_START,
    ),
    # ---- Sự kiện ----
    Factor(
        "sue",
        "sự kiện",
        "Mã vừa công bố lợi nhuận quý vượt cùng kỳ năm trước nhiều (chuẩn hoá theo độ dao động lịch sử) tiếp tục "
        "tăng hơn trong tháng sau — giá trôi theo kết quả kinh doanh (post-earnings-announcement drift).",
        1,
        lambda c: c.fundamental("sue"),
        start=FUND_START,
    ),
)

FACTORS = FACTORS + FUND_FACTORS
BY_NAME = {f.name: f for f in FACTORS}
