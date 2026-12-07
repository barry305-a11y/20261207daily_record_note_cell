import streamlit as st
from supabase import create_client, Client
import pandas as pd
from datetime import date, datetime
import hashlib

# --- 頁面基本設定 (支援手機自適應) ---
st.set_page_config(page_title="每日功過格", page_icon="☯️", layout="centered")

# --- 連接 Supabase 資料庫 ---
# 部署時會從 Streamlit Secrets 讀取，本機測試可直接替換成您的網址與 Key
SUPABASE_URL = st.secrets.get("SUPABASE_URL", "您的_SUPABASE_PROJECT_URL")
SUPABASE_KEY = st.secrets.get("SUPABASE_KEY", "您的_SUPABASE_ANON_KEY")

@st.cache_resource
def init_connection() -> Client:
    return create_client(SUPABASE_URL, SUPABASE_KEY)

supabase = init_connection()

# --- 密碼加密輔助函式 ---
def hash_password(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()

# --- 登入與註冊模組 ---
def auth_section():
    st.title("☯️ 每日功過紀錄系統")
    tab1, tab2 = st.tabs(["🔑 登入", "📝 註冊新帳號"])
    
    with tab1:
        with st.form("login_form"):
            username = st.text_input("帳號")
            password = st.text_input("密碼", type="password")
            submitted = st.form_submit_button("登入", use_container_width=True)
            if submitted:
                res = supabase.table("users").select("*").eq("username", username).eq("password_hash", hash_password(password)).execute()
                if res.data:
                    st.session_state["user"] = res.data[0]
                    st.rerun()
                else:
                    st.error("帳號或密碼錯誤")

    with tab2:
        with st.form("register_form"):
            new_user = st.text_input("設定帳號 (英文或數字)")
            new_name = st.text_input("顯示名稱 / 暱稱")
            new_pass = st.text_input("設定密碼", type="password")
            reg_submitted = st.form_submit_button("註冊帳號", use_container_width=True)
            if reg_submitted:
                if not new_user or not new_pass or not new_name:
                    st.warning("請填寫所有欄位")
                else:
                    try:
                        supabase.table("users").insert({
                            "username": new_user,
                            "display_name": new_name,
                            "password_hash": hash_password(new_pass)
                        }).execute()
                        st.success("註冊成功！請切換至「登入」分頁進行登入。")
                    except Exception:
                        st.error("此帳號已被使用，請更換其他帳號。")

# --- 主應用程式 ---
def main_app():
    user = st.session_state["user"]
    
    # 頂部導覽列
    col1, col2 = st.columns([3, 1])
    with col1:
        st.markdown(f"### 👋 你好，{user['display_name']}")
    with col2:
        if st.button("登出", use_container_width=True):
            del st.session_state["user"]
            st.rerun()

    menu = st.tabs(["✍️ 每日勾選", "📊 自動統計報表", "⚙️ 管理功過選項"])

    # ==========================================
    # 分頁 1：每日勾選 (支援上午、下午、晚上分開紀錄)
    # ==========================================
    with menu[0]:
        c1, c2 = st.columns(2)
        with c1:
            selected_date = st.date_input("選擇日期", value=date.today())
        with c2:
            time_period = st.selectbox("選擇時段", ["上午", "下午", "晚上"])

        date_str = selected_date.isoformat()

        # 1. 取得目前「啟用中」的功過項目
        items_res = supabase.table("merit_items").select("*").eq("is_active", True).order("id").execute()
        active_items = items_res.data

        # 2. 取得該使用者在「該日、該時段」已勾選的紀錄
        logs_res = supabase.table("daily_logs").select("*").eq("user_id", user["id"]).eq("log_date", date_str).eq("time_period", time_period).execute()
        checked_item_ids = {log["item_id"] for log in logs_res.data}

        st.divider()
        with st.form("daily_check_form"):
            st.subheader(f"📅 {date_str} ({time_period})")
            
            col_good, col_bad = st.columns(2)
            selected_items = []

            with col_good:
                st.markdown("#### 🌟 善行 (加分)")
                for item in [i for i in active_items if i["category"] == "善行"]:
                    is_checked = item["id"] in checked_item_ids
                    if st.checkbox(f"{item['item_name']} (+{item['points']})", value=is_checked, key=f"chk_{item['id']}"):
                        selected_items.append(item)

            with col_bad:
                st.markdown("#### ⚠️ 過失 (扣分)")
                for item in [i for i in active_items if i["category"] == "過失"]:
                    is_checked = item["id"] in checked_item_ids
                    if st.checkbox(f"{item['item_name']} ({item['points']})", value=is_checked, key=f"chk_{item['id']}"):
                        selected_items.append(item)

            save_btn = st.form_submit_button("💾 儲存此時段紀錄", type="primary", use_container_width=True)
            
            if save_btn:
                # 先清除此時段舊紀錄，再寫入最新勾選狀態 (支援隨時修改當天勾選)
                supabase.table("daily_logs").delete().eq("user_id", user["id"]).eq("log_date", date_str).eq("time_period", time_period).execute()
                
                if selected_items:
                    new_rows = [{
                        "user_id": user["id"],
                        "log_date": date_str,
                        "time_period": time_period,
                        "item_id": item["id"],
                        "item_name_snapshot": item["item_name"],
                        "points_snapshot": item["points"]
                    } for item in selected_items]
                    supabase.table("daily_logs").insert(new_rows).execute()
                
                st.success(f"已成功儲存 {date_str} 【{time_period}】的功過紀錄！")
                st.rerun()

        # 顯示當日三個時段的即時小計
        today_all_res = supabase.table("daily_logs").select("*").eq("user_id", user["id"]).eq("log_date", date_str).execute()
        if today_all_res.data:
            df_today = pd.DataFrame(today_all_res.data)
            total_today = df_today["points_snapshot"].sum()
            st.info(f"📌 **{date_str} 全日累計總分：{total_today} 分**（共 {len(df_today)} 筆紀錄）")

    # ==========================================
    # 分頁 2：自動統計報表 (日 / 週 / 月 / 年自動彙整)
    # ==========================================
    with menu[1]:
        all_logs_res = supabase.table("daily_logs").select("*").eq("user_id", user["id"]).order("log_date", desc=True).execute()
        
        if not all_logs_res.data:
            st.info("目前尚無任何紀錄，請先至「每日勾選」開始記錄！")
        else:
            df = pd.DataFrame(all_logs_res.data)
            df["log_date"] = pd.to_datetime(df["log_date"])
            df["善行分數"] = df["points_snapshot"].apply(lambda x: x if x > 0 else 0)
            df["過失分數"] = df["points_snapshot"].apply(lambda x: x if x < 0 else 0)

            # 計算今日、本週、本月、今年累計
            today_ts = pd.Timestamp(date.today())
            current_year = today_ts.year
            current_month = today_ts.month
            current_week = today_ts.isocalendar().week

            day_score = df[df["log_date"] == today_ts]["points_snapshot"].sum()
            week_score = df[(df["log_date"].dt.isocalendar().year == current_year) & (df["log_date"].dt.isocalendar().week == current_week)]["points_snapshot"].sum()
            month_score = df[(df["log_date"].dt.year == current_year) & (df["log_date"].dt.month == current_month)]["points_snapshot"].sum()
            year_score = df[df["log_date"].dt.year == current_year]["points_snapshot"].sum()

            # 頂部數據卡片
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("今日總分", f"{day_score} 分")
            m2.metric("本週累計", f"{week_score} 分")
            m3.metric("本月累計", f"{month_score} 分")
            m4.metric("今年累計", f"{year_score} 分")

            st.divider()
            period_view = st.radio("選擇檢視週期彙整：", ["每日明細", "每週彙整", "每月彙整", "每年彙整"], horizontal=True)

            if period_view == "每日明細":
                summary = df.groupby(df["log_date"].dt.strftime("%Y-%m-%d")).agg(
                    善行加分=("善行分數", "sum"),
                    過失扣分=("過失分數", "sum"),
                    當日淨得分=("points_snapshot", "sum")
                ).sort_index(ascending=False)
                st.dataframe(summary, use_container_width=True)

            elif period_view == "每週彙整":
                df["週次"] = df["log_date"].dt.strftime("%Y-W%V")
                summary = df.groupby("週次").agg(
                    善行加分=("善行分數", "sum"),
                    過失扣分=("過失分數", "sum"),
                    單週淨得分=("points_snapshot", "sum")
                ).sort_index(ascending=False)
                st.dataframe(summary, use_container_width=True)

            elif period_view == "每月彙整":
                df["月份"] = df["log_date"].dt.strftime("%Y-%m")
                summary = df.groupby("月份").agg(
                    善行加分=("善行分數", "sum"),
                    過失扣分=("過失分數", "sum"),
                    單月淨得分=("points_snapshot", "sum")
                ).sort_index(ascending=False)
                st.dataframe(summary, use_container_width=True)

            elif period_view == "每年彙整":
                df["年份"] = df["log_date"].dt.strftime("%Y")
                summary = df.groupby("年份").agg(
                    善行加分=("善行分數", "sum"),
                    過失扣分=("過失分數", "sum"),
                    年度淨得分=("points_snapshot", "sum")
                ).sort_index(ascending=False)
                st.dataframe(summary, use_container_width=True)

            # 展開查看歷史流水帳
            with st.expander("🔍 查看所有時段詳細勾選紀錄"):
                detail_df = df[["log_date", "time_period", "item_name_snapshot", "points_snapshot"]].copy()
                detail_df["log_date"] = detail_df["log_date"].dt.strftime("%Y-%m-%d")
                detail_df.columns = ["日期", "時段", "項目名稱", "分數"]
                st.dataframe(detail_df, use_container_width=True, hide_index=True)

    # ==========================================
    # 分頁 3：新增或停用功過選項 (不影響過去紀錄)
    # ==========================================
    with menu[2]:
        st.subheader("➕ 新增功過項目")
        with st.form("add_item_form"):
            c_cat, c_name, c_pts = st.columns([1, 2, 1])
            with c_cat:
                cat = st.selectbox("類別", ["善行", "過失"])
            with c_name:
                name = st.text_input("項目名稱 (例如：日行一善)")
            with c_pts:
                pts = st.number_input("分數", min_value=1, max_value=100, value=1)
            
            if st.form_submit_button("新增項目", use_container_width=True):
                if name.strip():
                    final_pts = pts if cat == "善行" else -abs(pts)
                    supabase.table("merit_items").insert({
                        "category": cat,
                        "item_name": name.strip(),
                        "points": final_pts,
                        "is_active": True
                    }).execute()
                    st.success(f"已新增：{name} ({final_pts} 分)")
                    st.rerun()

        st.divider()
        st.subheader("📋 管理現有項目（停用不會影響歷史分數）")
        all_items = supabase.table("merit_items").select("*").order("id").execute().data
        
        for item in all_items:
            col_a, col_b, col_c = st.columns([3, 1, 1])
            status_text = "🟢 啟用中" if item["is_active"] else "⚪ 已停用"
            with col_a:
                st.write(f"**[{item['category']}]** {item['item_name']} ({item['points']} 分)")
            with col_b:
                st.write(status_text)
            with col_c:
                btn_label = "停用" if item["is_active"] else "重新啟用"
                if st.button(btn_label, key=f"toggle_{item['id']}", use_container_width=True):
                    supabase.table("merit_items").update({"is_active": not item["is_active"]}).eq("id", item["id"]).execute()
                    st.rerun()

# --- 程式進入點 ---
if "user" not in st.session_state:
    auth_section()
else:
    main_app()