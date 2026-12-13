import base64
import hashlib
import hmac
import io
import json
from datetime import date, datetime, timezone
from typing import Callable, Optional
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from supabase import Client, create_client

# --- 頁面基本設定 (必須是第一個 Streamlit 指令；支援手機自適應) ---
st.set_page_config(page_title="每日功過格", page_icon="☯️", layout="centered")

# ==========================================
# 常數與設定
# ==========================================
TZ = ZoneInfo("Asia/Taipei")
PERIODS = ["上午", "下午", "晚上"]
MIN_PASSWORD_LEN = 4
BCRYPT_ROUNDS = 12
PAGE_SIZE = 1000  # Supabase 單次查詢預設上限為 1000 筆

# 週期 → (strftime 格式, 索引欄位名稱, 淨得分欄位名稱)
# 週次使用 ISO 格式 (%G-W%V)，避免跨年週標籤錯誤
FREQ_FORMAT = {"日": "%Y-%m-%d", "週": "%G-W%V", "月": "%Y-%m", "年": "%Y"}
FREQ_INDEX_NAME = {"日": "日期", "週": "週次", "月": "月份", "年": "年份"}
NET_LABEL = {"日": "當日淨得分", "週": "單週淨得分", "月": "單月淨得分", "年": "年度淨得分"}

CHART_VIEWS = {"按日趨勢": "日", "按週趨勢": "週", "按月趨勢": "月"}
TABLE_VIEWS = {"每日明細": "日", "每週彙整": "週", "每月彙整": "月", "每年彙整": "年"}

# 趨勢圖線條設定：(欄位, 顏色, 線寬, 線型, 標記大小)
TREND_TRACES = [
    ("善行加分", "#2E8B57", 2.5, None, 7),
    ("過失扣分", "#DC143C", 2.5, None, 7),
    ("淨得分", "#1E90FF", 3, "dot", 8),
]

# 預設功過項目：(類別, 名稱, 分數)
DEFAULT_ITEMS = [
    ("善行", "準時作息 / 早起", 1),
    ("善行", "鍛鍊身體 / 氣功", 1),
    ("善行", "靜心五分鐘 / 心平", 1),
    ("善行", "主動幫助他人 / 每日一善", 1),
    ("善行", "情緒平和 / 耐心溝通", 1),
    ("善行", "閱讀或運動 30 分鐘", 1),
    ("過失", "熬夜 / 拖延工作", -1),
    ("過失", "違規 / 闖紅燈", -1),
    ("過失", "口出惡言 / 發脾氣", -1),
    ("過失", "浪費時間過度滑手機", -1),
]


def get_secret(key: str, default=None):
    """讀取 Streamlit secrets；缺少設定檔或欄位時回傳預設值。"""
    try:
        return st.secrets[key]
    except (KeyError, FileNotFoundError):
        return default


ADMIN_USERNAME = get_secret("ADMIN_USERNAME")  # 未設定時沒有任何管理員（請在 Secrets 設定）

# --- 連接 Supabase 資料庫 ---
SUPABASE_URL = str(get_secret("SUPABASE_URL") or "").strip()
# 優先使用伺服器端專用的 service key（可略過 RLS）；未設定時沿用原本的 SUPABASE_KEY（anon key）
SUPABASE_SERVICE_KEY = str(get_secret("SUPABASE_SERVICE_KEY") or "").strip()
SUPABASE_KEY = SUPABASE_SERVICE_KEY or str(get_secret("SUPABASE_KEY") or "").strip()
if not SUPABASE_URL or not SUPABASE_KEY:
    st.error("尚未設定 SUPABASE_URL / SUPABASE_KEY，請至 Streamlit 的 Secrets 設定後重新啟動。")
    st.stop()
if not (SUPABASE_URL.isascii() and SUPABASE_KEY.isascii()):
    st.error(
        "Secrets 內的網址或金鑰含有中文或全形字元，通常是把說明文字當成金鑰貼上了。"
        "請到 Streamlit 的 Secrets，確認 SUPABASE_URL、SUPABASE_KEY、SUPABASE_SERVICE_KEY 都是實際的值。"
    )
    st.stop()


# 資料庫 schema：正式環境不需設定（預設 public）；測試 App 在 Secrets 設定 SUPABASE_SCHEMA = "test"
SUPABASE_SCHEMA = get_secret("SUPABASE_SCHEMA", "public")
IS_TEST_ENV = SUPABASE_SCHEMA != "public"


@st.cache_resource
def init_connection(schema: str) -> Client:
    if schema == "public":
        return create_client(SUPABASE_URL, SUPABASE_KEY)
    from supabase.client import ClientOptions  # 僅測試環境需要
    return create_client(SUPABASE_URL, SUPABASE_KEY, options=ClientOptions(schema=schema))


supabase = init_connection(SUPABASE_SCHEMA)


def key_role(key: str) -> str:
    """判斷金鑰角色（只讀取金鑰中公開的角色欄位，不會顯示金鑰內容）。"""
    if key.startswith("sb_secret_"):
        return "secret（伺服器端）"
    if key.startswith("sb_publishable_"):
        return "publishable（前端公開用）"
    try:
        payload = key.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return str(json.loads(base64.urlsafe_b64decode(payload)).get("role", "未知"))
    except Exception:
        return "無法判斷"


def show_env_banner():
    """測試環境醒目提示，避免和正式環境搞混。"""
    if IS_TEST_ENV:
        key_type = "service key" if SUPABASE_SERVICE_KEY else "anon key"
        st.warning(f"🧪 測試環境：目前連線至 `{SUPABASE_SCHEMA}` schema（使用 {key_type}），資料不會影響正式環境。")


def show_debug_error(e: Exception):
    """僅測試環境顯示詳細錯誤，正式環境不外洩內部資訊。"""
    if IS_TEST_ENV:
        st.code(str(e.json()) if callable(getattr(e, "json", None)) else str(e))


# st.fragment 需要較新版 Streamlit；舊版則退回一般函式（功能不變，只是互動時會整頁重跑）
fragment = getattr(st, "fragment", lambda func: func)


# ==========================================
# 通用輔助函式
# ==========================================
def today_tw() -> date:
    """以台灣時區取得今天日期（避免伺服器為 UTC 時日期差一天）。"""
    return datetime.now(TZ).date()


def _bcrypt():
    """延遲載入 bcrypt：套件有問題時只影響登入／改密碼，不會讓整個頁面空白。"""
    try:
        import bcrypt
        return bcrypt
    except ImportError:
        st.error("缺少 bcrypt 套件，請在 requirements.txt 加入一行 `bcrypt` 後重新部署。")
        st.stop()


def legacy_hash(password: str) -> str:
    """舊版密碼雜湊（無鹽 SHA-256），僅用於驗證尚未升級的舊帳號。"""
    return hashlib.sha256(password.encode()).hexdigest()


def _prehash(password: str) -> bytes:
    """先轉成固定長度，避免 bcrypt 對超過 72 bytes 的密碼截斷或報錯（例如較長的中文密碼）。"""
    return base64.b64encode(hashlib.sha256(password.encode()).digest())


def hash_password(password: str) -> str:
    """新版密碼雜湊：bcrypt（含隨機鹽）。"""
    bc = _bcrypt()
    return bc.hashpw(_prehash(password), bc.gensalt(BCRYPT_ROUNDS)).decode()


def verify_password(password: str, stored: str) -> tuple[bool, bool]:
    """回傳 (是否正確, 是否需要升級為 bcrypt)。同時相容新舊兩種格式。"""
    if stored.startswith("$2"):
        try:
            return _bcrypt().checkpw(_prehash(password), stored.encode()), False
        except ValueError:
            return False, False
    return hmac.compare_digest(legacy_hash(password), stored), True


def validate_new_password(password: str, confirm: Optional[str] = None) -> Optional[str]:
    """回傳錯誤訊息；驗證通過則回傳 None。"""
    if len(password) < MIN_PASSWORD_LEN:
        return f"密碼長度請至少設定 {MIN_PASSWORD_LEN} 個字元"
    if confirm is not None and password != confirm:
        return "兩次輸入的密碼不一致，請重新確認"
    return None


def authenticate(username: str, password: str) -> Optional[dict]:
    """驗證帳密；成功回傳不含密碼雜湊的使用者資料。
    舊格式（SHA-256）的帳號在登入成功後會自動升級為 bcrypt，使用者不需要任何動作。"""
    res = (
        supabase.table("users")
        .select("id, username, display_name, password_hash")
        .eq("username", username.strip())
        .execute()
    )
    if not res.data:
        return None
    row = res.data[0]

    ok, needs_upgrade = verify_password(password, row.get("password_hash") or "")
    if not ok:
        return None

    if needs_upgrade:
        try:
            supabase.table("users").update({"password_hash": hash_password(password)}).eq("id", row["id"]).execute()
        except Exception:
            pass  # 升級失敗不影響登入，下次登入會再嘗試

    return {"id": row["id"], "username": row["username"], "display_name": row["display_name"]}


def fetch_all(build_query: Callable) -> list:
    """分頁取回全部資料，避免超過 1000 筆時被靜默截斷。
    build_query 必須回傳「已排序」的查詢物件，分頁才會穩定。"""
    rows, start = [], 0
    while True:
        batch = build_query().range(start, start + PAGE_SIZE - 1).execute().data or []
        rows.extend(batch)
        if len(batch) < PAGE_SIZE:
            return rows
        start += PAGE_SIZE


def flash(message: str):
    """跨 st.rerun() 顯示的提示訊息（直接 success 後 rerun 會來不及顯示）。"""
    st.session_state["_flash"] = message


def show_flash():
    message = st.session_state.pop("_flash", None)
    if message:
        st.toast(message, icon="✅")


# ==========================================
# 使用說明
# ==========================================
GUIDE_COMMON = """
#### 📱 1. 加到手機桌面（像 App 一樣點開就用）
> 💡 **重要提醒**：請務必複製網址貼到手機原生瀏覽器開啟，**避免直接用 LINE 內建瀏覽器**，連線會更穩定。
* **iPhone（使用 Safari 開啟）**：點下方 **「分享」圖示**（方框向上箭頭）→ 往下滑選 **「加入主畫面」** → 按右上角 **「新增」**。
* **Android（使用 Chrome 開啟）**：點右上角 **「⋮」選單** → 選 **「安裝並建立捷徑」**（若出現二選一請選「建立捷徑」）→ 按 **「新增」**。

---

#### 🔑 2. 註冊與隱私說明
* 首次使用請切換至 **「📝 註冊新帳號」**，設定英文/數字帳號、顯示暱稱與密碼（至少 4 碼）。
* 註冊後系統會自動匯入預設善行與過失項目，切換至 **「🔑 登入」** 即可進入個人專屬空間（每位成員資料完全獨立保密）。

---

#### ✍️ 3. 每日三步驟紀錄
1. **分時段勾選**：進入 **「✍️ 每日勾選」**，選擇日期與時段（上午 / 下午 / 晚上），勾選善行或過失後按 **「💾 儲存此時段紀錄」**。
2. **單日反思心得**：滑到頁面下方填寫今日反省或感恩事項，按 **「✍️ 儲存今日心得」**。
3. **查看統計報表**：切換至 **「📊 自動統計報表」**，可隨時檢視日/週/月/年分數、趨勢圖，或一鍵下載 Excel 備份。
"""

GUIDE_EXTRA = """
---

#### ⚙️ 4. 自訂項目與常見問題排解
* **調整功過清單**：在 **「⚙️ 我的功過清單」** 可新增個人專屬項目、停用不需要的項目（不影響歷史分數），或點擊 **「🔄 同步補齊最新預設項目」**。
* **畫面轉圈圈載入較久**：若一段時間無人使用，雲端主機約需 **30～60 秒** 喚醒啟動，請耐心稍候再重新整理；若為 iPhone 使用者仍卡住，可至手機「設定」→「Apple 帳號」→「iCloud」暫時關閉 **「私密轉送」** 後重試。
"""


def render_user_guide(is_home: bool = True):
    """使用說明（首頁與登入後共用）。"""
    st.markdown(GUIDE_COMMON)
    if not is_home:
        st.markdown(GUIDE_EXTRA)


# ==========================================
# 功過項目查詢（短時間快取；項目有異動時需呼叫 fetch_items.clear()）
# ==========================================
@st.cache_data(ttl=60, show_spinner=False)
def fetch_items(user_id: int, active_only: bool = False) -> list:
    query = (
        supabase.table("merit_items")
        .select("id, category, item_name, points, is_active")
        .eq("user_id", user_id)
    )
    if active_only:
        query = query.eq("is_active", True)
    return query.order("id").execute().data or []


# ==========================================
# 預設功過項目
# ==========================================
def get_default_items(user_id: int) -> list[dict]:
    return [
        {"user_id": user_id, "category": cat, "item_name": name, "points": pts, "is_active": True}
        for cat, name, pts in DEFAULT_ITEMS
    ]


def sync_default_items_for_user(user_id: int) -> int:
    """為既有使用者補齊缺少的預設項目，回傳新增筆數。"""
    existing = (
        supabase.table("merit_items")
        .select("category, item_name")
        .eq("user_id", user_id)
        .execute()
        .data
    )
    existing_keys = {(row["category"], row["item_name"]) for row in existing}
    missing_items = [
        item for item in get_default_items(user_id)
        if (item["category"], item["item_name"]) not in existing_keys
    ]
    if missing_items:
        supabase.table("merit_items").insert(missing_items).execute()
    return len(missing_items)


# ==========================================
# 資料處理 / 統計
# ==========================================
def prepare_logs_df(rows: list) -> pd.DataFrame:
    """將紀錄轉為 DataFrame，並加上善行／過失分數欄位。"""
    df = pd.DataFrame(rows)
    df["log_date"] = pd.to_datetime(df["log_date"])
    df["善行分數"] = df["points_snapshot"].clip(lower=0)
    df["過失分數"] = df["points_snapshot"].clip(upper=0)
    df["time_period"] = pd.Categorical(df["time_period"], categories=PERIODS, ordered=True)
    return df.sort_values(["log_date", "time_period"], ascending=[False, True], kind="stable").reset_index(drop=True)


def summarize(df: pd.DataFrame, freq: str, net_label: str = "淨得分", ascending: bool = False) -> pd.DataFrame:
    """依日／週／月／年彙總善行、過失與淨得分（不會修改傳入的 df）。"""
    key = df["log_date"].dt.strftime(FREQ_FORMAT[freq]).rename(FREQ_INDEX_NAME[freq])
    result = df.groupby(key).agg(
        善行加分=("善行分數", "sum"),
        過失扣分=("過失分數", "sum"),
    )
    result[net_label] = result["善行加分"] + result["過失扣分"]
    return result.sort_index(ascending=ascending)


def build_detail_df(df: pd.DataFrame) -> pd.DataFrame:
    detail = df[["log_date", "time_period", "item_name_snapshot", "points_snapshot"]].copy()
    detail["log_date"] = detail["log_date"].dt.strftime("%Y-%m-%d")
    return detail.rename(columns={
        "log_date": "日期",
        "time_period": "時段",
        "item_name_snapshot": "項目名稱",
        "points_snapshot": "分數",
    })


def valid_notes(notes_data: list) -> list:
    """濾掉空白心得。"""
    return [n for n in notes_data if n.get("note_content") and n["note_content"].strip()]


def generate_excel_report(df_logs: pd.DataFrame, notes_data: list) -> bytes:
    """產生多工作表 Excel 報表（含單日心得）。僅在使用者按下按鈕時才呼叫。"""
    notes_df = (
        pd.DataFrame(valid_notes(notes_data), columns=["log_date", "note_content"])
        .sort_values("log_date", ascending=False)
        .rename(columns={"log_date": "日期", "note_content": "單日反思心得"})
    )

    sheets = {
        "每日統計彙整": summarize(df_logs, "日", NET_LABEL["日"]).reset_index(),
        "每週統計彙整": summarize(df_logs, "週", NET_LABEL["週"]).reset_index(),
        "每月統計彙整": summarize(df_logs, "月", NET_LABEL["月"]).reset_index(),
        "每年統計彙整": summarize(df_logs, "年", NET_LABEL["年"]).reset_index(),
        "所有時段詳細明細": build_detail_df(df_logs),
        "每日反思心得": notes_df,
    }

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        for sheet_name, sheet_df in sheets.items():
            sheet_df.to_excel(writer, index=False, sheet_name=sheet_name)
    return output.getvalue()


# ==========================================
# 登入與註冊
# ==========================================
def render_login_form():
    with st.form("login_form"):
        username = st.text_input("帳號")
        password = st.text_input("密碼", type="password")
        if st.form_submit_button("登入", use_container_width=True):
            user = authenticate(username, password)
            if user:
                st.session_state["user"] = user
                st.rerun()
            else:
                st.error("帳號或密碼錯誤")


def render_register_form():
    with st.form("register_form"):
        new_user = st.text_input("設定帳號 (英文或數字)")
        new_name = st.text_input("顯示名稱 / 暱稱")
        new_pass = st.text_input(f"設定密碼 (至少 {MIN_PASSWORD_LEN} 碼)", type="password")
        if not st.form_submit_button("註冊帳號", use_container_width=True):
            return

        if not new_user.strip() or not new_pass or not new_name.strip():
            st.warning("請填寫所有欄位")
            return
        error = validate_new_password(new_pass)
        if error:
            st.warning(error)
            return

        try:
            insert_res = supabase.table("users").insert({
                "username": new_user.strip(),
                "display_name": new_name.strip(),
                "password_hash": hash_password(new_pass),
            }).execute()
        except Exception as e:
            if "23505" in str(e) or "duplicate" in str(e).lower():
                st.error("此帳號已被使用，請換一個帳號。")
            else:
                st.error("註冊失敗，請確認網路連線是否正常後再試一次。")
                show_debug_error(e)
            return

        if not insert_res.data:
            st.error("註冊失敗，請稍後再試。")
            return

        try:
            sync_default_items_for_user(insert_res.data[0]["id"])
            st.success("註冊成功！已為您建立預設功過清單，請切換至「登入」分頁。")
        except Exception as e:
            st.warning("帳號已建立，但預設清單匯入失敗。登入後可至「⚙️ 我的功過清單」點擊「同步補齊最新預設項目」。")
            show_debug_error(e)


def auth_section():
    show_env_banner()
    st.title("☯️ 每日功過紀錄系統")
    st.caption("每日三省吾身・累積善行・個人資料獨立保密")

    with st.expander("📖 第一次使用？點此查看【使用說明與手機桌面捷徑教學】", expanded=False):
        render_user_guide(is_home=True)

    tab_login, tab_register = st.tabs(["🔑 登入", "📝 註冊新帳號"])
    with tab_login:
        render_login_form()
    with tab_register:
        render_register_form()


# ==========================================
# 分頁 1：每日勾選 + 單日備註心得
# ==========================================
def save_period_logs(user_id, date_str, time_period, active_items, selected_items, checked_item_ids):
    """只寫入「有變動」的項目：先新增新勾選的，再刪除取消勾選的。
    已停用項目的歷史紀錄不會被動到。"""
    active_ids = {i["id"] for i in active_items}
    selected_ids = {i["id"] for i in selected_items}

    to_insert = [i for i in selected_items if i["id"] not in checked_item_ids]
    to_delete = (checked_item_ids & active_ids) - selected_ids

    if to_insert:
        supabase.table("daily_logs").insert([{
            "user_id": user_id,
            "log_date": date_str,
            "time_period": time_period,
            "item_id": item["id"],
            "item_name_snapshot": item["item_name"],
            "points_snapshot": item["points"],
        } for item in to_insert]).execute()

    if to_delete:
        (
            supabase.table("daily_logs")
            .delete()
            .eq("user_id", user_id)
            .eq("log_date", date_str)
            .eq("time_period", time_period)
            .in_("item_id", list(to_delete))
            .execute()
        )


def render_daily_tab(user: dict):
    user_id = user["id"]

    c1, c2 = st.columns(2)
    with c1:
        selected_date = st.date_input("選擇日期", value=today_tw())
    with c2:
        time_period = st.selectbox("選擇時段", PERIODS)
    date_str = selected_date.isoformat()

    active_items = fetch_items(user_id, active_only=True)
    # 一次取回當日所有時段，再於本地篩選當前時段
    day_logs = (
        supabase.table("daily_logs")
        .select("item_id, time_period, points_snapshot")
        .eq("user_id", user_id)
        .eq("log_date", date_str)
        .execute()
        .data
    )
    checked_item_ids = {log["item_id"] for log in day_logs if log["time_period"] == time_period}

    st.divider()
    if not active_items:
        st.warning("您目前沒有啟用中的功過項目，請先至「⚙️ 我的功過清單」新增或同步項目！")
    else:
        with st.form("daily_check_form"):
            st.subheader(f"📅 {date_str} ({time_period})")
            selected_items = []
            sections = [("善行", "#### 🌟 善行 (加分)"), ("過失", "#### ⚠️ 過失 (扣分)")]
            for col, (category, title) in zip(st.columns(2), sections):
                with col:
                    st.markdown(title)
                    for item in (i for i in active_items if i["category"] == category):
                        if st.checkbox(
                            f"{item['item_name']} ({item['points']:+})",
                            value=item["id"] in checked_item_ids,
                            # key 含日期與時段，切換時不會沿用舊的勾選狀態
                            key=f"chk_{date_str}_{time_period}_{item['id']}",
                        ):
                            selected_items.append(item)

            if st.form_submit_button("💾 儲存此時段紀錄", type="primary", use_container_width=True):
                save_period_logs(user_id, date_str, time_period, active_items, selected_items, checked_item_ids)
                flash(f"已成功儲存 {date_str} 【{time_period}】的功過紀錄！")
                st.rerun()

    if day_logs:
        total_today = sum(log["points_snapshot"] for log in day_logs)
        st.info(f"📌 **{date_str} 全日累計總分：{total_today} 分**（共 {len(day_logs)} 筆紀錄）")

    st.divider()
    st.subheader(f"📝 {date_str} 單日反思與心得備註")

    note_rows = (
        supabase.table("daily_notes")
        .select("note_content")
        .eq("user_id", user_id)
        .eq("log_date", date_str)
        .execute()
        .data
    )
    existing_note = (note_rows[0]["note_content"] or "") if note_rows else ""

    with st.form("daily_note_form"):
        note_text = st.text_area(
            "記錄今日反省、感恩事件或明日改進方向（不分時段，每日一則）：",
            value=existing_note,
            height=110,
            key=f"note_{date_str}",
            placeholder="例如：今天下午開會時差點失去耐心，還好有深呼吸提醒自己；明天要提早 15 分鐘出門...",
        )
        if st.form_submit_button("✍️ 儲存今日心得", use_container_width=True):
            supabase.table("daily_notes").upsert(
                {
                    "user_id": user_id,
                    "log_date": date_str,
                    "note_content": note_text.strip(),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                },
                on_conflict="user_id,log_date",
            ).execute()
            flash(f"已儲存 {date_str} 的單日反思心得！")
            st.rerun()


# ==========================================
# 分頁 2：自動統計報表
# ==========================================
@fragment
def render_trend_section(df: pd.DataFrame):
    st.subheader("📈 善惡分數趨勢變化")
    chart_view = st.radio("選擇趨勢圖時間粒度：", list(CHART_VIEWS), horizontal=True, key="chart_radio")

    trend_df = summarize(df, CHART_VIEWS[chart_view], "淨得分", ascending=True).reset_index()
    x_col = trend_df.columns[0]

    fig = go.Figure()
    for col, color, width, dash, size in TREND_TRACES:
        line = dict(color=color, width=width)
        if dash:
            line["dash"] = dash
        fig.add_trace(go.Scatter(
            x=trend_df[x_col], y=trend_df[col],
            mode="lines+markers", name=col,
            line=line, marker=dict(size=size),
        ))
    fig.update_layout(
        xaxis_title="時間",
        yaxis_title="分數",
        hovermode="x unified",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        margin=dict(l=10, r=10, t=35, b=10),
        height=340,
    )
    st.plotly_chart(fig, use_container_width=True)


@fragment
def render_summary_table_section(df: pd.DataFrame):
    st.subheader("📋 週期彙整數據表")
    table_view = st.radio("選擇檢視週期：", list(TABLE_VIEWS), horizontal=True, key="table_radio")
    freq = TABLE_VIEWS[table_view]
    st.dataframe(summarize(df, freq, NET_LABEL[freq]), use_container_width=True)


def render_report_tab(user: dict):
    user_id = user["id"]

    logs = fetch_all(lambda: (
        supabase.table("daily_logs")
        .select("log_date, time_period, item_name_snapshot, points_snapshot")
        .eq("user_id", user_id)
        .order("log_date", desc=True)
        .order("time_period")
        .order("item_id")
    ))
    notes = fetch_all(lambda: (
        supabase.table("daily_notes")
        .select("log_date, note_content")
        .eq("user_id", user_id)
        .order("log_date", desc=True)
    ))

    if not logs:
        st.info("目前尚無任何勾選紀錄，請先至「每日勾選」開始記錄！")
        return

    df = prepare_logs_df(logs)

    # --- 今日 / 本週 / 本月 / 今年 累計 ---
    today = pd.Timestamp(today_tw())

    def score_in_current(freq: str):
        key = df["log_date"].dt.strftime(FREQ_FORMAT[freq])
        return df.loc[key == today.strftime(FREQ_FORMAT[freq]), "points_snapshot"].sum()

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("今日總分", f"{score_in_current('日')} 分")
    m2.metric("本週累計", f"{score_in_current('週')} 分")
    m3.metric("本月累計", f"{score_in_current('月')} 分")
    m4.metric("今年累計", f"{score_in_current('年')} 分")

    # Excel 只在按下按鈕時才產生；資料沒變動就沿用上次的結果
    kept_notes = valid_notes(notes)
    sig = (
        user_id, len(df), str(df["log_date"].max()), int(df["points_snapshot"].sum()),
        len(kept_notes), sum(len(n["note_content"].strip()) for n in kept_notes),
    )
    excel_state = st.session_state.get("excel_report")
    if excel_state and excel_state["sig"] == sig:
        st.download_button(
            label="📥 下載完整個人 Excel 報表 (.xlsx)",
            data=excel_state["data"],
            file_name=f"{user['display_name']}_功過紀錄報表_{today_tw().isoformat()}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
        )
    elif st.button("📦 產生 Excel 報表", use_container_width=True):
        with st.spinner("報表產生中…"):
            st.session_state["excel_report"] = {"sig": sig, "data": generate_excel_report(df, notes)}
        st.rerun()

    st.divider()
    render_trend_section(df)
    st.divider()
    render_summary_table_section(df)

    with st.expander("🔍 查看所有時段詳細勾選紀錄"):
        st.dataframe(build_detail_df(df), use_container_width=True, hide_index=True)

    with st.expander("📖 查看歷史單日反思心得"):
        notes_to_show = kept_notes
        if not notes_to_show:
            st.write("尚無心得紀錄。")
        for n in notes_to_show:
            st.markdown(f"**🗓️ {n['log_date']}**")
            st.info(n["note_content"])


# ==========================================
# 分頁 3：管理個人專屬功過清單
# ==========================================
def render_items_tab(user: dict):
    user_id = user["id"]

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
            clean_name = name.strip()
            if not clean_name:
                st.warning("請輸入項目名稱")
            elif any(i["category"] == cat and i["item_name"] == clean_name for i in fetch_items(user_id)):
                st.warning(f"「{clean_name}」已在您的{cat}清單中")
            else:
                final_pts = int(pts) if cat == "善行" else -int(pts)
                supabase.table("merit_items").insert({
                    "user_id": user_id,
                    "category": cat,
                    "item_name": clean_name,
                    "points": final_pts,
                    "is_active": True,
                }).execute()
                fetch_items.clear()
                flash(f"已新增：{clean_name} ({final_pts} 分)")
                st.rerun()

    st.divider()
    st.subheader("🔄 同步最新預設項目")
    st.caption("只會補齊您清單中尚未擁有的預設項目，不會覆蓋既有項目或影響歷史紀錄。")
    if st.button("🔄 同步補齊最新預設項目", use_container_width=True):
        added_count = sync_default_items_for_user(user_id)
        fetch_items.clear()
        flash(f"已為您補齊 {added_count} 個新預設項目！" if added_count else "您的清單已包含所有最新預設項目。")
        st.rerun()

    st.divider()
    st.subheader("📋 我的現有項目（停用不影響歷史分數）")
    my_items = fetch_items(user_id)

    if not my_items:
        st.info("目前尚未建立任何項目，請從上方表單新增或點擊同步預設項目。")
        return

    for item in my_items:
        col_a, col_b, col_c = st.columns([3, 1, 1])
        with col_a:
            st.write(f"**[{item['category']}]** {item['item_name']} ({item['points']} 分)")
        with col_b:
            st.write("🟢 啟用中" if item["is_active"] else "⚪ 已停用")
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
                fetch_items.clear()
                st.rerun()


# ==========================================
# 分頁 4：帳號設定 (修改暱稱與登入密碼)
# ==========================================
def render_account_tab(user: dict):
    user_id = user["id"]

    st.subheader("👤 個人基本資料")
    st.write(f"**登入帳號：** `{user['username']}`")

    with st.form("update_profile_form"):
        new_display_name = st.text_input("顯示名稱 / 暱稱", value=user["display_name"])
        if st.form_submit_button("更新顯示名稱", use_container_width=True):
            if new_display_name.strip():
                supabase.table("users").update({"display_name": new_display_name.strip()}).eq("id", user_id).execute()
                st.session_state["user"]["display_name"] = new_display_name.strip()
                flash("顯示名稱已更新！")
                st.rerun()
            else:
                st.warning("顯示名稱不可為空")

    st.divider()
    st.subheader("🔑 修改登入密碼")
    with st.form("change_password_form"):
        old_pass = st.text_input("請輸入目前密碼", type="password")
        new_pass_1 = st.text_input(f"請輸入新密碼 (至少 {MIN_PASSWORD_LEN} 碼)", type="password")
        new_pass_2 = st.text_input("請再次確認新密碼", type="password")

        if st.form_submit_button("確認修改密碼", type="primary", use_container_width=True):
            if not old_pass or not new_pass_1 or not new_pass_2:
                st.warning("請完整填寫所有密碼欄位")
            elif not authenticate(user["username"], old_pass):
                st.error("目前密碼輸入錯誤，請重新確認")
            elif (error := validate_new_password(new_pass_1, new_pass_2)):
                st.error(error)
            else:
                supabase.table("users").update({"password_hash": hash_password(new_pass_1)}).eq("id", user_id).execute()
                st.success("✅ 密碼修改成功！下次登入請使用新密碼。")


# ==========================================
# 分頁 5：使用說明
# ==========================================
# ==========================================
# 分頁 6：管理員後台 (僅限管理員可見)
# ==========================================
def fetch_all_users() -> list:
    """取得全部成員（不含密碼雜湊）。若資料表沒有 created_at 欄位則自動退回。"""
    try:
        query = supabase.table("users").select("id, username, display_name, created_at")
        return query.order("id").execute().data or []
    except Exception:
        query = supabase.table("users").select("id, username, display_name")
        return query.order("id").execute().data or []


def render_admin_tab(user: dict):
    if not ADMIN_USERNAME or user["username"] != ADMIN_USERNAME:  # 雙重確認，不只靠選單隱藏
        st.error("無權限存取此頁面。")
        return
    st.subheader("🛠️ 管理員後台：成員帳號查詢與密碼重設")
    st.caption("此分頁僅管理員帳號可見，用於協助成員查詢忘記的帳號或重設密碼。")
    st.caption(f"資料庫連線金鑰角色：{key_role(SUPABASE_KEY)}（開啟 RLS 前，請確認為 secret 或 service_role）")

    users_data = fetch_all_users()

    # --- 區塊 1：成員帳號查詢 ---
    st.markdown("#### 🔍 1. 查詢成員帳號")
    search_kw = st.text_input(
        "輸入暱稱或帳號關鍵字搜尋（留白則顯示全部成員）",
        placeholder="例如：小明 或 wang123",
        key="admin_search_kw",
    )

    if users_data:
        df_users = pd.DataFrame(users_data)
        kw = search_kw.strip()
        if kw:
            mask = (
                df_users["username"].fillna("").str.contains(kw, case=False, regex=False)
                | df_users["display_name"].fillna("").str.contains(kw, case=False, regex=False)
            )
            df_filtered = df_users[mask]
        else:
            df_filtered = df_users

        if df_filtered.empty:
            st.info("找不到符合條件的成員。")
        else:
            df_display = df_filtered.rename(columns={
                "id": "編號",
                "username": "登入帳號",
                "display_name": "顯示暱稱",
                "created_at": "註冊時間",
            })
            st.dataframe(df_display, use_container_width=True, hide_index=True)
            st.caption(f"共顯示 {len(df_display)} 位成員（系統總註冊人數：{len(df_users)} 位）")
    else:
        st.info("目前尚無任何註冊使用者。")

    st.divider()

    # --- 區塊 2：一鍵重設成員密碼 ---
    st.markdown("#### 🔑 2. 重設成員登入密碼")
    name_map = {u["username"]: u.get("display_name") or "" for u in users_data if u.get("username")}

    if not name_map:
        st.info("目前沒有可重設密碼的帳號。")
        return

    with st.form("admin_reset_pwd_form"):
        target_username = st.selectbox(
            "選擇要重設密碼的成員帳號",
            options=list(name_map),
            format_func=lambda uname: f"{uname}（{name_map[uname]}）",
        )
        temp_password = st.text_input(
            f"設定新／臨時密碼（至少 {MIN_PASSWORD_LEN} 碼）",
            type="password",
            placeholder="例如：1234",
        )
        confirm_temp_password = st.text_input("再次確認新密碼", type="password")

        if st.form_submit_button("🔄 確認重設該成員密碼", type="primary", use_container_width=True):
            if not temp_password or not confirm_temp_password:
                st.warning("請完整輸入新密碼與確認密碼。")
            elif (error := validate_new_password(temp_password, confirm_temp_password)):
                st.error(error)
            else:
                (
                    supabase.table("users")
                    .update({"password_hash": hash_password(temp_password)})
                    .eq("username", target_username)
                    .execute()
                )
                st.success(
                    f"✅ 已成功重設帳號 `{target_username}` 的密碼！"
                    "請通知該成員使用新密碼登入（建議登入後於「帳號設定」自行修改）。"
                )


# ==========================================
# 主應用程式
# ==========================================
PAGES = {
    "✍️ 每日勾選": render_daily_tab,
    "📊 自動統計報表": render_report_tab,
    "⚙️ 我的功過清單": render_items_tab,
    "🔐 帳號設定": render_account_tab,
    "📖 使用說明": lambda user: render_user_guide(is_home=False),
}


def main_app():
    user = st.session_state["user"]
    is_admin = bool(ADMIN_USERNAME) and user["username"] == ADMIN_USERNAME
    show_env_banner()
    show_flash()

    col1, col2 = st.columns([3, 1])
    with col1:
        role_badge = " 🛡️ 管理員" if is_admin else ""
        st.markdown(f"### 👋 你好，{user['display_name']}{role_badge}")
    with col2:
        if st.button("登出", use_container_width=True):
            st.session_state.clear()
            st.rerun()

    pages = dict(PAGES)
    if is_admin:
        pages["🛠️ 管理員後台"] = render_admin_tab

    # 只渲染選取的頁面（st.tabs 會每次 rerun 執行所有分頁，造成不必要的資料庫查詢）
    selected_page = st.radio(
        "功能選單", list(pages), horizontal=True, label_visibility="collapsed", key="nav_page"
    )
    st.divider()
    try:
        pages[selected_page](user)
    except Exception as e:
        # 測試環境：Streamlit Cloud 會遮蔽資料庫錯誤內容，這裡直接顯示以便除錯（正式環境不顯示）
        if IS_TEST_ENV and type(e).__name__ == "APIError":
            st.error("🧪 資料庫錯誤（僅測試環境顯示詳細內容）")
            show_debug_error(e)
            st.stop()
        raise


# --- 程式進入點 ---
if "user" not in st.session_state:
    auth_section()
else:
    main_app()
