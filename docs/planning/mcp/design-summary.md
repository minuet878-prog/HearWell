# 聽伴公開唯讀 MCP Server 設計摘要

日期：2026-11-26

對應決策：[ADR 0085](../../adr/0085-public-read-only-mcp-server.md)

## 1. 目標與邊界

- **端點網址**：`https://tingpal.tw/mcp`（Streamable HTTP，無狀態 `stateless_http=True`、`json_response=True`）。
- **執行模式**：使用官方 Python `mcp` SDK，在 VPS 以獨立輕量 ASGI 服務執行，由 Nginx 轉發 `/mcp`；Django 主站維持 WSGI 不動，MCP 服務**完全不連資料庫**。
- **不做的事（本階段）**：
  - 不存取任何使用者帳號、登入狀態或個人健康紀錄（不做 OAuth 2.1）。
  - 不納入 HHIE-S / HHIA-S 等問卷作答與計分。
  - 不將提問、參數或呼叫統計寫入資料庫（不動同意書版本與隱私權說明）。
  - 不修改現有聽伴公開網頁模板。

---

## 2. 工具清單（共 5 支，皆重用 `screening/` 單一來源）

每支工具皆回傳**結構化資料（JSON）＋ 繁體中文重點摘要、免責聲明、查核日期（`YYYY/MM/DD`）與 `https://tingpal.tw/...` 完整連結**。

### 2.1 `estimate_hearing_aid_subsidy` — 助聽器補助引導與試算
- **重用模組**：`screening/subsidy_estimate.py`（`estimate()`）
- **輸入（皆為可選字串，缺題時自動回傳下一題與合法選項）**：
  - `certificate`: `"has"`｜`"planning"`｜`"none"`
  - `progress`: `"no_form"`｜`"has_form"`｜`"applied"`｜`"notice"`
  - `grade`: `"basic"`｜`"mid"`｜`"advanced"`｜`"cros"`
  - `ears`: `"one"`｜`"both"`
  - `household`: `"general"`｜`"near_low"`｜`"low"`
  - `mild_at_65`: `"yes"`｜`"no"`｜`"unsure"`
  - `elder`: `"yes"`｜`"no"`
- **輸出**：
  - 條件未齊：`status: "needs_more_info"`、`next_question`（欄位名、中文題目、選項清單）。
  - 條件齊全：`status: "result"`、`max_amount`（整數或 `null`）、`amount_words`、`each_aid`、`next_step`（含完整連結）、`reminders`、`amount_note`、`young_note`、`sources`、`checked_on`、`page_url`（`/guide/subsidy`）。
  - 非法選項值回傳清楚的驗證錯誤與合法選項清單。

### 2.2 `find_assistive_device_centres` — 各縣市輔具資源中心查詢
- **重用模組**：`screening/device_centres.py`（`CENTRES_BY_COUNTY`）
- **輸入**：
  - `county`（可選字串，例如 `"台北市"`、`"臺北市"`、`"台中"`，自動正規化 `台 → 臺` 與常見簡稱；不填時回傳所有可查縣市清單）
- **輸出**：
  - 查詢縣市、輔具中心清單（名稱、顯示電話與分機、撥號字串 `tel:`）、對應頁面連結（`/guide/form-9#issuer-title`）。

### 2.3 `find_assessment_hospitals` — 衛福部聽覺機能身障鑑定醫院查詢
- **重用模組**：`screening/assessment_hospitals.py`（`roster()`）
- **輸入**：
  - `county`（可選字串，同樣支援 `台 → 臺` 與簡稱正規化；不填且無關鍵字時回傳名冊版本與可查縣市清單）
  - `keyword`（可選字串，依醫院名稱篩選）
- **輸出**：
  - 名冊版本 `version`、符合的醫院清單（`county`、`name`）、總筆數、對應頁面連結（`/guide/assessment#hospitals-title`）。

### 2.4 `interpret_audiogram` — 聽力圖判讀、身障鑑定比率估算與語言香蕉區
- **重用模組**：`screening/audiogram.py`（`interpret()`、`assessment_estimate()`、`speech_banana()`、`fitting_advice()`、`readable_for_aid_wearer()`）
- **輸入**：
  - `source`（必填）：`"clinical"`（醫院／診所／聽力所聽力檢查）｜`"self_test"`（自我測試，例如 Apple 聽力測試）
  - `points`（必填陣列，每筆含 `ear`: `"right"`｜`"left"`、`conduction`: `"air"`｜`"bone"` 預設 `"air"`、`frequency`: 合法頻率、`db`: 合法分貝範圍、`no_response`: 布林預設 `false`）
  - `wearing_hearing_aid`（可選布林，預設 `false`）
  - `life_impact_level`（可選字串）：`"normal"`｜`"mild_to_moderate"`｜`"severe"`（用於未戴助聽器且輕度聽損時的選配建議判斷）
- **臨床紅線與驗證**：
  - `0` dB 為合法數值，不當作空值。
  - `source == "self_test"` 時**不計算也不輸出** b230 身障鑑定比率，明確回傳 `available: false` 與原因（ADR 0068）；同時允許低至 `-20` dB 且精確到 `1` dB 的氣導輸入（比照 Apple 聽力測試）。
  - `source == "clinical"` 時氣導與骨導依 `audiogram.py` 範圍驗證（氣導 `-10~120`、骨導 `-10~80`）。
  - 未戴助聽器的輕度聽損（26–40 dB）若未提供 `life_impact_level`，依 ADR 0067 回傳 `fitting_advice: "questionnaire-first"`，建議先完成生活影響問卷。
  - 回傳結果包含：左右耳 `pta`、`degree`、`type`、`no_response`、`disability_assessment`、`fitting_advice`、`speech_banana`（各注音群與聽伴查核日期）、固定免責聲明與相關聽伴頁面連結。

### 2.5 `search_hearing_faq` — 聽伴 FAQ 問答查詢
- **重用模組**：`screening/qa_assistant/matching.py`（`match()`）與 `screening/qa_assistant/content.py`（`FAQS`、`TOPICS`、`BY_CODE`、`URGENT_CODE`）
- **輸入（可擇一或組合）**：
  - `query`（可選字串，中文提問，沿用既有字對比對與同義詞正規化）
  - `topic`（可選字串，列舉該主題下所有 FAQ）
  - `code`（可選字串，取得指定題目的完整回答）
- **輸出**：
  - 比對成功：回傳題目、去除 HTML 標籤並將站內相對連結轉為 `https://tingpal.tw/...` 的乾淨文字答案、`referral` 標記（是否為轉介答案）、`sources`、`checked_on`、`page_url`（`/qa/<code>`）。
  - 比對不到（嚴守寧缺勿濫）：`matched: false`，附急症就醫提醒（`URGENT_CODE`）與可查題目索引，絕不自行生成醫療回答。

---

## 3. 程式碼架構與標準檢查

為避免與官方 `mcp` 套件撞名，程式碼放在獨立模組 `screening/mcp_server/`：

| 檔案 | 職責 |
|---|---|
| `screening/mcp_server/__init__.py` | 模組說明與匯出 |
| `screening/mcp_server/tools.py` | 5 支工具的輸入驗證、正規化、呼叫既有 `screening/` 模組、組裝結構化資料與中文摘要（純函式，易於單元測試） |
| `screening/mcp_server/server.py` | 建立官方 `mcp` SDK 伺服器實例、註冊 5 支工具與型別 schema |
| `screening/mcp_server/asgi.py` | 直接使用 SDK 的 Starlette ASGI app 與啟停流程，提供 `/mcp`、網域與瀏覽器來源檢查、`X-Robots-Tag: noindex` |
| `screening/tests/test_mcp_server.py` | 單元測試＋HTTP/ASGI 整合測試（含 MCP handshake、`tools/list`、`tools/call`、臨床紅線、Host 白名單 421、CORS、noindex） |
| `docs/deployment/mcp-service.md` | VPS 新增 `hearwell-mcp.service`、Nginx `/mcp` 限流與反代、以及上線驗證清單 |

### 安全性與專案規範檢核
- **Host 白名單**：透過官方 SDK `TransportSecuritySettings`，依 `ALLOWED_HOSTS`（預設開發用 `127.0.0.1`、`localhost`）防 DNS rebinding。
- **瀏覽器跨站請求（CORS）**：僅套用於 `/mcp`，同時用 SDK 驗證請求來源。瀏覽器可從 `SITE_URL` 及 `MCP_ALLOWED_ORIGINS` 設定的來源發送 `GET`、`POST`、`DELETE`、`OPTIONS`。放行 `Mcp-Session-Id`、`Mcp-Protocol-Version`、`Content-Type`、`Accept` 並讓瀏覽器讀取 `Mcp-Session-Id`，不帶憑證。伺服器用戶端可以直接連線。
- **搜尋引擎**：回應帶 `X-Robots-Tag: noindex`，不納入 sitemap。
- **日期格式**：所有對外顯示日期統一 `%Y/%m/%d`（符合 `test_standards.py` 檢查）。
- **問卷代碼檢查**：避免在 `screening/mcp_server/` 出現硬編碼問卷代碼字串（符合 `QuestionnaireCodeTests`）。
- **交叉審查提醒**：本功能涉及聽力圖分級、身障鑑定門檻與補助計算暴露，實作自審完成後，合併前建議照 `AGENTS.md` 評估是否執行交叉審查。

---

## 4. 預計 TDD 實作步驟

1. 安裝並鎖定官方 `mcp` SDK（與 `uvicorn`）版本至 `requirements.txt`（確認 `pip` 與本機 `py313` 環境相容）。
2. 先寫 `screening/tests/test_mcp_server.py`（純邏輯工具測試 → 確認紅燈），再實作 `screening/mcp_server/tools.py` 至綠燈。
3. 補上 ASGI / Streamable HTTP 端對端測試（handshake、`tools/list`、`tools/call`、Host 白名單 421、CORS、noindex），實作 `server.py` 與 `asgi.py` 至綠燈。
4. 補寫 `docs/deployment/mcp-service.md` 與更新 `scripts/deploy.sh`（僅在確認 `hearwell-mcp` 服務存在時重載，避免尚未在 VPS 建服務前就讓自動部署失敗）。
5. 執行全套 Django 測試、`test_standards.py`、`ruff check`、`ruff format --check` 並進行自審。
