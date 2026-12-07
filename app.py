import streamlit as st
from supabase import create_client, Client
import pandas as pd
import plotly.graph_objects as go
from datetime import date, datetime
import hashlib
import io

# --- 頁面基本設定 (支援手機自適應) ---
st.set_page_config(page_title="每日功過格", page_icon="☯️", layout="centered")

# --- 連接 Supabase 資料庫 ---
SUPABASE_URL = st.secrets.get("SUPABASE_URL", "您的_SUPABASE_PROJECT_URL")
SUPABASE_KEY = st.secrets.get("SUPABASE_KEY", "您的_SUPABASE_ANON_KEY")

@st.cache_resource
def init_connection() -> Client:
    return create_client(SUPABASE_URL, SUPABASE_KEY)

supabase = init_connection()

# --- 密碼加密輔助函式 ---
def hash_password(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()

# --- 預設功過項目清單 ---
def get_default_items(user_id: int) -> list[dict]:
    return [
        {"user_id": user_id, "category": "善行", "item_name": "準時作息 / 早起", "points": 1, "is_active": True},
        {"user_id": user_id, "category": "善行", "item_name": "鍛鍊身體 / 氣功", "points": 1, "is_active": True},
        {"user_id": user_id, "category": "善行", "item_name": "靜心五分鐘 / 心平", "points": 1, "is_active": True},
        {"user_id": user_id, "category": "善行", "item_name": "主動幫助他人 / 每日一善", "points": 1, "is_active": True},
        {"user_id": user_id, "category": "善行", "item_name": "情緒平和 / 耐心溝通", "points": 1, "is_active": True},
        {"user_id": user_id, "category": "善行", "item_name": "閱讀或運動 30 分鐘", "points": 1, "is_active": True},
        {"user_id": user_id, "category": "過失", "item_name": "熬夜 / 拖延工作", "points": -1, "is_active": True},
        {"user_id": user_id, "category": "過失", "item_name": "違規 / 闖紅燈", "points": -1, "is_active": True},
        {"user_id": user_id, "category": "過失", "item_name": "口出惡言 / 發脾氣", "points": -1, "is_active": True},
        {"user_id": user_id, "category": "過失", "item_name": "浪費時間過度滑手機", "points": -1, "is_active": True},
    ]

# --- 為新註冊使用者建立預設功過項目 ---
def init_default_items_for_user(user_id: int):
    default_items = get_default_items(user_id)
    if default_items:
        supabase.table("merit_items").insert(default_items).execute()

# --- 為既有使用者同步補齊缺少的最新預設項目 ---
def sync_default_items_for_user(user_id: int) -> int:
    default_items = get_default_items(user_id)
    existing = (
        supabase.table("merit_items")
        .select("category, item_name")
        .eq("user_id", user_id)
        .execute()
        .data
    )
    existing_keys = {(row["category"], row["item_name"]) for row in existing}
    missing_items = [
        item for item in default_items
        if (item["category"], item["item_name"]) not in existing_keys
    ]
    if missing_items:
        supabase.table("merit_items").insert(missing_items).execute()
    return len(missing_items)

# --- 產生多工作表 Excel 報表輔助函式 (含單日心得) ---
def generate_excel_report(df_logs: pd.DataFrame, notes_data: list) -> bytes:
    output = io.BytesIO()
    
    daily_df = df_logs.groupby(df_logs["log_date"].dt.strftime("%Y-%m-%d")).agg(
        善行加分=("善行分數", "sum"),
        過失扣分=("過失分數", "sum"),
        當日淨得分=("points_snapshot", "sum")
    ).sort_index(ascending=False).reset_index().rename(columns={"log_date": "日期"})

    df_temp = df_logs.copy()
    df_temp["週次"] = df_temp["log_date"].dt.strftime("%Y-W%V")
    weekly_df = df_temp.groupby("週次").agg(
        善行加分=("善行分數", "sum"),
        過失扣分=("過失分數", "sum"),
        單週淨得分=("points_snapshot", "sum")
    ).sort_index(ascending=False).reset_index()

    df_temp["月份"] = df_temp["log_date"].dt.strftime("%Y-%m")
    monthly_df = df_temp.groupby("月份").agg(
        善行加分=("善行分數", "sum"),
        過失扣分=("過失分數", "sum"),
        單月淨得分=("points_snapshot", "sum")
    ).sort_index(ascending=False).reset_index()

    detail_df = df_logs[["log_date", "time_period", "item_name_snapshot", "points_snapshot"]].copy()
    detail_df["log_date"] = detail_df["log_date"].dt.strftime("%Y-%m-%d")
    detail_df.columns = ["日期", "時段", "項目名稱", "分數"]

    if notes_data:
        notes_df = pd.DataFrame(notes_data)[["log_date", "note_content"]].copy()
        notes_df = notes_df[notes_df["note_content"].notna() & (notes_df["note_content"].str.strip() != "")]
        notes_df = notes_df.sort_values("log_date", ascending=False)
        notes_df.columns = ["日期", "單日反思心得"]
    else:
        notes_df = pd.DataFrame(columns=["日期", "單日反思心得"])

    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        daily_df.to_excel(writer, index=False, sheet_name="每日統計彙整")
        weekly_df.to_excel(writer, index=False, sheet_name="每週統計彙整")
        monthly_df.to_excel(writer, index=False, sheet_name="每月統計彙整")
        detail_df.to_excel(writer, index=False, sheet_name="所有時段詳細明細")
        notes_df.to_excel(writer, index=False, sheet_name="每日反思心得")

    return output.getvalue()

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
                res = (
                    supabase.table("users")
                    .select("*")
                    .eq("username", username.strip())
                    .eq("password_hash", hash_password(password))
                    .execute()
                )
                if res.data:
                    st.session_state["user"] = res.data[0]
                    st.rerun()
                else:
                    st.error("帳號或密碼錯誤")

    with tab2:
        with st.form("register_form"):
            new_user = st.text_input("設定帳號 (英文或數字)")
            new_name = st.text_input("顯示名稱 / 暱稱")
            new_pass = st.text_input("設定密碼 (至少 4 碼)", type="password")
            reg_submitted = st.form_submit_button("註冊帳號", use_container_width=True)
            if reg_submitted:
                if not new_user.strip() or not new_pass or not new_name.strip():
                    st.warning("請填寫所有欄位")
                elif len(new_pass) < 4:
                    st.warning("密碼長度請至少設定 4 個字元")
                else:
                    try:
                        insert_res = supabase.table("users").insert({
                            "username": new_user.strip(),
                            "display_name": new_name.strip(),
                            "password_hash": hash_password(new_pass)
                        }).execute()
                        
                        if insert_res.data:
                            created_user_id = insert_res.data[0]["id"]
                            init_default_items_for_user(created_user_id)
                            
                        st.success("註冊成功！已為您建立預設功過清單，請切換至「登入」分頁。")
                    except Exception:
                        st.error("註冊失敗，請確認帳號是否已被使用或網路連線是否正常。")

# --- 主應用程式 ---
def main_app():
    user = st.session_state["user"]
    user_id = user["id"]
    
    col1, col2 = st.columns([3, 1])
    with col1:
        st.markdown(f"### 👋 你好，{user['display_name']}")
    with col2:
        if st.button("登出", use_container_width=True):
            del st.session_state["user"]
            st.rerun()

    menu = st.tabs(["✍️ 每日勾選", "📊 自動統計報表", "⚙️ 我的功過清單", "🔐 帳號設定"])

    # ==========================================
    # 分頁 1：每日勾選 + 單日備註心得
    # ==========================================
    with menu[0]:
        c1, c2 = st.columns(2)
        with c1:
            selected_date = st.date_input("選擇日期", value=date.today())
        with c2:
            time_period = st.selectbox("選擇時段", ["上午", "下午", "晚上"])

        date_str = selected_date.isoformat()

        items_res = (
            supabase.table("merit_items")
            .select("*")
            .eq("user_id", user_id)
            .eq("is_active", True)
            .order("id")
            .execute()
        )
        active_items = items_res.data

        logs_res = (
            supabase.table("daily_logs")
            .select("*")
            .eq("user_id", user_id)
            .eq("log_date", date_str)
            .eq("time_period", time_period)
            .execute()
        )
        checked_item_ids = {log["item_id"] for log in logs_res.data}

        st.divider()
        if not active_items:
            st.warning("您目前沒有啟用中的功過項目，請先至「⚙️ 我的功過清單」新增或同步項目！")
        else:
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
                    (
                        supabase.table("daily_logs")
                        .delete()
                        .eq("user_id", user_id)
                        .eq("log_date", date_str)
                        .eq("time_period", time_period)
                        .execute()
                    )
                    
                    if selected_items:
                        new_rows = [{
                            "user_id": user_id,
                            "log_date": date_str,
                            "time_period": time_period,
                            "item_id": item["id"],
                            "item_name_snapshot": item["item_name"],
                            "points_snapshot": item["points"]
                        } for item in selected_items]
                        supabase.table("daily_logs").insert(new_rows).execute()
                    
                    st.success(f"已成功儲存 {date_str} 【{time_period}】的功過紀錄！")
                    st.rerun()

        today_all_res = (
            supabase.table("daily_logs")
            .select("*")
            .eq("user_id", user_id)
            .eq("log_date", date_str)
            .execute()
        )
        if today_all_res.data:
            df_today = pd.DataFrame(today_all_res.data)
            total_today = df_today["points_snapshot"].sum()
            st.info(f"📌 **{date_str} 全日累計總分：{total_today} 分**（共 {len(df_today)} 筆紀錄）")

        st.divider()
        st.subheader(f"📝 {date_str} 單日反思與心得備註")
        
        note_res = (
            supabase.table("daily_notes")
            .select("*")
            .eq("user_id", user_id)
            .eq("log_date", date_str)
            .execute()
        )
        existing_note = note_res.data[0]["note_content"] if note_res.data else ""

        with st.form("daily_note_form"):
            note_text = st.text_area(
                "記錄今日反省、感恩事件或明日改進方向（不分時段，每日一則）：",
                value=existing_note,
                height=110,
                placeholder="例如：今天下午開會時差點失去耐心，還好有深呼吸提醒自己；明天要提早 15 分鐘出門..."
            )
            save_note_btn = st.form_submit_button("✍️ 儲存今日心得", use_container_width=True)
            
            if save_note_btn:
                supabase.table("daily_notes").upsert(
                    {
                        "user_id": user_id,
                        "log_date": date_str,
                        "note_content": note_text.strip(),
                        "updated_at": datetime.now().isoformat()
                    },
                    on_conflict="user_id,log_date"
                ).execute()
                st.success(f"已儲存 {date_str} 的單日反思心得！")
                st.rerun()

    # ==========================================
    # 分頁 2：自動統計報表
    # ==========================================
    with menu[1]:
        all_logs_res = (
            supabase.table("daily_logs")
            .select("*")
            .eq("user_id", user_id)
            .order("log_date", desc=True)
            .execute()
        )
        all_notes_res = (
            supabase.table("daily_notes")
            .select("*")
            .eq("user_id", user_id)
            .order("log_date", desc=True)
            .execute()
        )
        
        if not all_logs_res.data:
            st.info("目前尚無任何勾選紀錄，請先至「每日勾選」開始記錄！")
        else:
            df = pd.DataFrame(all_logs_res.data)
            df["log_date"] = pd.to_datetime(df["log_date"])
            df["善行分數"] = df["points_snapshot"].apply(lambda x: x if x > 0 else 0)
            df["過失分數"] = df["points_snapshot"].apply(lambda x: x if x < 0 else 0)

            today_ts = pd.Timestamp(date.today())
            current_year = today_ts.year
            current_month = today_ts.month
            current_week = today_ts.isocalendar().week

            day_score = df[df["log_date"] == today_ts]["points_snapshot"].sum()
            week_score = df[(df["log_date"].dt.isocalendar().year == current_year) & (df["log_date"].dt.isocalendar().week == current_week)]["points_snapshot"].sum()
            month_score = df[(df["log_date"].dt.year == current_year) & (df["log_date"].dt.month == current_month)]["points_snapshot"].sum()
            year_score = df[df["log_date"].dt.year == current_year]["points_snapshot"].sum()

            m1, m2, m3, m4 = st.columns(4)
            m1.metric("今日總分", f"{day_score} 分")
            m2.metric("本週累計", f"{week_score} 分")
            m3.metric("本月累計", f"{month_score} 分")
            m4.metric("今年累計", f"{year_score} 分")

            excel_bytes = generate_excel_report(df, all_notes_res.data)
            file_name = f"{user['display_name']}_功過紀錄報表_{date.today().isoformat()}.xlsx"
            st.download_button(
                label="📥 一鍵下載完整個人 Excel 報表 (.xlsx)",
                data=excel_bytes,
                file_name=file_name,
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True
            )

            st.divider()

            st.subheader("📈 善惡分數趨勢變化")
            chart_period = st.radio(
                "選擇趨勢圖時間粒度：",
                ["按日趨勢", "按週趨勢", "按月趨勢"],
                horizontal=True,
                key="chart_radio"
            )

            df_chart = df.copy()
            if chart_period == "按日趨勢":
                df_chart["時間軸"] = df_chart["log_date"].dt.strftime("%Y-%m-%d")
            elif chart_period == "按週趨勢":
                df_chart["時間軸"] = df_chart["log_date"].dt.strftime("%Y-W%V")
            else:
                df_chart["時間軸"] = df_chart["log_date"].dt.strftime("%Y-%m")

            trend_df = (
                df_chart.groupby("時間軸")
                .agg(
                    善行加分=("善行分數", "sum"),
                    過失扣分=("過失分數", "sum"),
                    淨得分=("points_snapshot", "sum")
                )
                .sort_index(ascending=True)
                .reset_index()
            )

            fig = go.Figure()
            fig.add_trace(go.Scatter(
                x=trend_df["時間軸"], y=trend_df["善行加分"],
                mode="lines+markers", name="善行加分",
                line=dict(color="#2E8B57", width=2.5), marker=dict(size=7)
            ))
            fig.add_trace(go.Scatter(
                x=trend_df["時間軸"], y=trend_df["過失扣分"],
                mode="lines+markers", name="過失扣分",
                line=dict(color="#DC143C", width=2.5), marker=dict(size=7)
            ))
            fig.add_trace(go.Scatter(
                x=trend_df["時間軸"], y=trend_df["淨得分"],
                mode="lines+markers", name="淨得分",
                line=dict(color="#1E90FF", width=3, dash="dot"), marker=dict(size=8)
            ))

            fig.update_layout(
                xaxis_title="時間",
                yaxis_title="分數",
                hovermode="x unified",
                legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
                margin=dict(l=10, r=10, t=35, b=10),
                height=340
            )
            st.plotly_chart(fig, use_container_width=True)

            st.divider()

            st.subheader("📋 週期彙整數據表")
            period_view = st.radio(
                "選擇檢視週期：",
                ["每日明細", "每週彙整", "每月彙整", "每年彙整"],
                horizontal=True,
                key="table_radio"
            )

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

            with st.expander("🔍 查看所有時段詳細勾選紀錄"):
                detail_df = df[["log_date", "time_period", "item_name_snapshot", "points_snapshot"]].copy()
                detail_df["log_date"] = detail_df["log_date"].dt.strftime("%Y-%m-%d")
                detail_df.columns = ["日期", "時段", "項目名稱", "分數"]
                st.dataframe(detail_df, use_container_width=True, hide_index=True)

            with st.expander("📖 查看歷史單日反思心得"):
                valid_notes = [n for n in all_notes_res.data if n.get("note_content") and n["note_content"].strip()]
                if not valid_notes:
                    st.write("尚無心得紀錄。")
                else:
                    for n in valid_notes:
                        st.markdown(f"**🗓️ {n['log_date']}**")
                        st.info(n["note_content"])

    # ==========================================
    # 分頁 3：管理個人專屬功過清單 + 一鍵同步最新預設項目
    # ==========================================
    with menu[2]:
        st.subheader("➕ 新增我的專屬功過項目")
        with st.form("add_item_form"):
            c_cat, c_name, c_pts = st.columns([1, 2, 1])
            with c_cat:
                cat = st.selectbox("類別", ["善行", "過失"])
            with c_name:
                name = st.text_input("項目名稱 (例如：晨間靜坐 15 分鐘)")
            with c_pts:
                pts = st.number_input("分數", min_value=1, max_value=100, value=1)
            
            if st.form_submit_button("新增至我的清單", use_container_width=True):
                if name.strip():
                    final_pts = pts if cat == "善行" else -abs(pts)
                    supabase.table("merit_items").insert({
                        "user_id": user_id,
                        "category": cat,
                        "item_name": name.strip(),
                        "points": final_pts,
                        "is_active": True
                    }).execute()
                    st.success(f"已新增：{name} ({final_pts} 分)")
                    st.rerun()

        st.divider()
        st.subheader("🔄 同步最新預設項目")
        st.caption("只會補齊您清單中尚未擁有的預設項目，不會覆蓋既有項目或影響歷史紀錄。")
        if st.button("🔄 同步補齊最新預設項目", use_container_width=True):
            added_count = sync_default_items_for_user(user_id)
            if added_count > 0:
                st.success(f"已為您補齊 {added_count} 個新預設項目！")
            else:
                st.info("您的清單已包含所有最新預設項目。")
            st.rerun()

        st.divider()
        st.subheader("📋 我的現有項目（停用不影響歷史分數）")
        my_items = (
            supabase.table("merit_items")
            .select("*")
            .eq("user_id", user_id)
            .order("id")
            .execute()
            .data
        )
        
        if not my_items:
            st.info("目前尚未建立任何項目，請從上方表單新增或點擊同步預設項目。")
        else:
            for item in my_items:
                col_a, col_b, col_c = st.columns([3, 1, 1])
                status_text = "🟢 啟用中" if item["is_active"] else "⚪ 已停用"
                with col_a:
                    st.write(f"**[{item['category']}]** {item['item_name']} ({item['points']} 分)")
                with col_b:
                    st.write(status_text)
                with col_c:
                    btn_label = "停用" if item["is_active"] else "重新啟用"
                    if st.button(btn_label, key=f"toggle_{item['id']}", use_container_width=True):
                        (
                            supabase.table("merit_items")
                            .update({"is_active": not item["is_active"]})
                            .eq("id", item["id"])
                            .eq("user_id", user_id)
                            .execute()
                        )
                        st.rerun()

    # ==========================================
    # 分頁 4：帳號設定 (修改暱稱與登入密碼)
    # ==========================================
    with menu[3]:
        st.subheader("👤 個人基本資料")
        st.write(f"**登入帳號：** `{user['username']}`")
        
        with st.form("update_profile_form"):
            new_display_name = st.text_input("顯示名稱 / 暱稱", value=user["display_name"])
            if st.form_submit_button("更新顯示名稱", use_container_width=True):
                if new_display_name.strip():
                    supabase.table("users").update({"display_name": new_display_name.strip()}).eq("id", user_id).execute()
                    st.session_state["user"]["display_name"] = new_display_name.strip()
                    st.success("顯示名稱已更新！")
                    st.rerun()
                else:
                    st.warning("顯示名稱不可為空")

        st.divider()
        st.subheader("🔑 修改登入密碼")
        with st.form("change_password_form"):
            old_pass = st.text_input("請輸入目前密碼", type="password")
            new_pass_1 = st.text_input("請輸入新密碼 (至少 4 碼)", type="password")
            new_pass_2 = st.text_input("請再次確認新密碼", type="password")
            
            if st.form_submit_button("確認修改密碼", type="primary", use_container_width=True):
                if not old_pass or not new_pass_1 or not new_pass_2:
                    st.warning("請完整填寫所有密碼欄位")
                elif hash_password(old_pass) != user["password_hash"]:
                    st.error("目前密碼輸入錯誤，請重新確認")
                elif len(new_pass_1) < 4:
                    st.warning("新密碼長度請至少設定 4 個字元")
                elif new_pass_1 != new_pass_2:
                    st.error("兩次輸入的新密碼不一致")
                else:
                    new_hash = hash_password(new_pass_1)
                    supabase.table("users").update({"password_hash": new_hash}).eq("id", user_id).execute()
                    st.session_state["user"]["password_hash"] = new_hash
                    st.success("✅ 密碼修改成功！下次登入請使用新密碼。")

# --- 程式進入點 ---
if "user" not in st.session_state:
    auth_section()
else:
    main_app()

