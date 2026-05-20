# lấy tất cả các mã cổ phiếu từ 3 sàn HNX, HOSE và UPCOM 
# rồi lưu vào file config/tickers.yaml để các module khác dùng chung

import os
import yaml
import pandas as pd
from vnstock import listing_companies

def generate_industry_tickers_yaml():
    print("⏳ Đang kết nối lên sàn để cào dữ liệu và phân loại theo Ngành...")
    
    try:
        # 1. Kéo toàn bộ dữ liệu công ty
        df = listing_companies()
        
        # 2. Tìm đúng cột chứa thông tin Tên Ngành
        industry_col = None
        for col in ['industry', 'sector', 'icb_name', 'icbName3rd']:
            if col in df.columns:
                industry_col = col
                break
                
        if not industry_col:
            print("⚠️ Không tìm thấy thông tin ngành trong dữ liệu tải về. Vui lòng kiểm tra lại phiên bản vnstock.")
            return

        print(f"✅ Đã tìm thấy dữ liệu phân ngành ở cột: '{industry_col}'")
        
        # 3. Lọc bỏ những mã bị lỗi hoặc không có tên ngành
        df_valid = df.dropna(subset=[industry_col])
        
        # 4. Gom nhóm cổ phiếu theo từng ngành
        yaml_data = {}
        industries = df_valid[industry_col].unique() # Lấy danh sách tất cả các ngành
        
        total_tickers = 0
        for ind in industries:
            ind_name = str(ind).strip()
            if ind_name: # Bỏ qua nếu tên ngành bị rỗng
                # Lấy tất cả các mã cổ phiếu thuộc ngành này
                tickers = df_valid[df_valid[industry_col] == ind_name]['ticker'].tolist()
                yaml_data[ind_name] = sorted(tickers)
                total_tickers += len(tickers)

        # 5. Ghi dữ liệu ra file tickers.yaml
        os.makedirs("config", exist_ok=True)
        file_path = "config/tickers.yaml"
        
        # Lưu ý: allow_unicode=True giúp hiển thị chuẩn Tiếng Việt có dấu trong file yaml
        with open(file_path, "w", encoding="utf-8") as f:
            yaml.dump(yaml_data, f, default_flow_style=False, sort_keys=True, allow_unicode=True)
            
        print(f"🎉 Tuyệt vời! Đã phân {total_tickers} mã vào {len(yaml_data)} nhóm ngành khác nhau.")
        print(f"📂 File đã lưu tại: {file_path}")

    except Exception as e:
        print(f"❌ Có lỗi xảy ra: {e}")

if __name__ == "__main__":
    generate_industry_tickers_yaml()