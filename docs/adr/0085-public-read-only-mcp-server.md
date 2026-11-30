# 0085 對外提供公開唯讀的獨立 MCP 服務

日期：2026-11-26（本人經兩輪點選確認，設計摘要見 [design-summary.md](../planning/mcp/design-summary.md)）

## 情況

希望讓外部 AI 助手（例如 Claude、ChatGPT、Antigravity 等）能直接呼叫聽伴經執業聽力師審定的專業規則與台灣本地資料（助聽器補助試算、各縣市輔具中心與鑑定醫院、聽力圖判讀、FAQ 問答），讓家屬與長輩在 AI 對話中也能取得正確資訊並回到聽伴網站。

聽伴目前主站是 Django 5.2（WSGI，由 Gunicorn 執行），部署在 Vultr 東京 VPS，存放個人健康資料並適用個資法；官方 Python `mcp` SDK 的 Streamable HTTP 端點需要 ASGI 介面執行。

## 決定

- **範圍限公開唯讀、不碰個人資料**：第一版 MCP 只開放不需登入、不存取資料庫的四組既有純邏輯（拆為 5 支工具）：助聽器補助試算、各縣市輔具中心查詢、衛福部聽力鑑定醫院查詢、聽力圖判讀（含身障鑑定比率估算與語言香蕉區）、聽伴 FAQ 問答查詢。個人健康紀錄與問卷作答不納入本階段。
- **使用官方 Python `mcp` SDK，並以獨立 ASGI 服務部署**：原本的 Django 主站維持 WSGI 不動，在 VPS 上另起一個輕量獨立的 ASGI 服務（例如 `hearwell-mcp.service`），由 Nginx 將 `https://tingpal.tw/mcp` 轉發過去，並以無狀態（stateless）模式執行。
- **完整對齊站內臨床規則**：聽力圖工具一律要求標明來源（聽力檢查／自我測試），自我測試不回傳身障鑑定估算（延續 ADR 0068）；未戴助聽器的輕度聽損需搭配生活影響分級才能給選配建議（延續 ADR 0067）。所有工具直接重用 `screening/` 既有模組，不另寫第二套公式或文案，回傳結構化資料搭配繁體中文重點摘要、免責聲明、查核日期與 `https://tingpal.tw/...` 完整連結。
- **安全、限流與隱私邊界**：
  - 防濫用由 Nginx 依來源 IP 限流，不寫入資料庫、不記錄工具呼叫參數或提問內容，沿用現有隱私權說明（主機連線紀錄保留 14 天），不升同意書版本。
  - `/mcp` 公開供伺服器端與桌面用戶端連線。瀏覽器跨站請求可從明列的來源連線（含設定後的 MCP Inspector），不帶 Cookie，放行 MCP 協定所需的標頭。透過官方 SDK 的 `transport_security` 檢查 `Host` 與瀏覽器送來的 `Origin`，回應帶 `X-Robots-Tag: noindex`。
- **第一版不改動站內公開網頁**：先完成 `/mcp` 服務、自動化測試與 VPS 部署指引，暫不在「關於聽伴」等頁面增加入口。

## 原因

- 四組工具皆為純規則與靜態查表，獨立成不連資料庫的 ASGI 服務可徹底隔離風險：即使 MCP 遭遇突發流量或重啟，也不影響主網站與 PostgreSQL，也無需把整個 Django 主站從 WSGI 改換為 ASGI。
- 沿用主網域 `https://tingpal.tw/mcp` 不需額外申請子網域 DNS 與憑證，對外清楚呈現為聽伴官方端點。
- 不存呼叫參數與統計次數，避免收集額外個資或健康資料，也不用動到同意書與資料庫 schema。
- 使用官方 Python `mcp` SDK 可確保符合最新 Streamable HTTP 協定規範，未來若要擴充功能（如 OAuth 2.1 或其他 MCP 能力）有標準路徑可循。

## 代價

- `requirements.txt` 會新增官方 `mcp` SDK 及其相依套件（Starlette、Uvicorn、Pydantic 等），相依套件體積與升級維護面變大。
- VPS 需額外建立一個 systemd 服務與 Nginx 的 `/mcp` 反代與限流區塊，`scripts/deploy.sh` 也要跟著重載 MCP 服務。
- 不寫資料庫代表後台暫時看不到各 MCP 工具的每月呼叫統計，只能從主機連線紀錄觀察整體狀態碼與流量。
- 若未來改動 `subsidy_estimate.py` 等草稿文案，MCP 輸出會同步變動（這是共用單一來源的預期行為）。
