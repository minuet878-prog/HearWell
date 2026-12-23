# 部署參考

[回文件首頁](../README.md)

- 本機開發與常用指令：見專案 [README](../../README.md)。
- 舊決策：[部署與環境](../decisions/deploy.md)。
- 本機私有 VPS 筆記已歸檔至本目錄的 `vpsdeploy.md`，延續不進版控；其他環境若沒有此檔，屬正常情況。

本目錄整理操作參考，不代表可以自行啟動、停止或修改服務；實際操作仍依專案工作指引及本人授權。

## 正式環境與自動部署

正式站 <https://tingpal.tw/> 在 Vultr 東京的 VPS 上，網站和 PostgreSQL 在同一台（[ADR 0041](../adr/0041-production-moved-to-own-vps.md)）。`main` 的 CI 通過後，`.github/workflows/deploy.yml` 用 SSH 連到 VPS 執行 `scripts/deploy.sh`，任何一步失敗就停止：

1. `git pull --ff-only` 拉最新的 `main`
2. `pip install -r requirements.txt`
3. `check --deploy --fail-level WARNING`：安全設定有任何警告就停止
4. 用 fnm 切到 `.node-version` 的 Node，`npm ci`、`npm run build`：建置前端
5. `collectstatic`
6. `migrate --plan` 印出要跑的 migration，再 `migrate`
7. `createcachetable`：忘記密碼頁限制次數用的快取表，已經有就什麼都不做
8. `loaddata questions_fixture.json`：載入 HHIE-S、IOI-HA 題目
9. `seed_questionnaires`：依問卷定義載入 HHIA-S、SSQ12-TW、THI、SADL 題目（不指定 id，不會蓋掉舊題目）
10. `sudo systemctl restart hearwell`，再連一次 `https://tingpal.tw/` 確認網站有回應

因為每次部署都會重新載入題目，已經上線的題目不能直接修改，要改題目就新增一個問卷定義（新 code）。

VPS 上的排程（systemd timer）：

| 時間（台灣） | 做什麼 |
|---|---|
| 每天 02:30 | 清除 90 天前的提問紀錄與意見回饋 |
| 每天 03:00 | 備份資料庫，VPS 留一份；Mac 每天拉回一份，刪除的資料在備份裡最多再留 10 天（[ADR 0042](../adr/0042-backups-keep-deleted-data-10-days.md)） |
| 每天 09:00 | 寄當天到期的重測提醒信和助聽器效益重測提醒信（`send_retest_reminders`，兩種合計一天最多 60 封） |

Render 上的舊站和 Neon 資料庫已在 2026-11-26 關閉（[ADR 0084](../adr/0084-shut-down-render-fallback.md)）。備份還原、排程設定、Search Console 的步驟見本頁下方各節。

## 環境變數

| 變數 | 必填 | 說明 |
|---|---|---|
| `DATABASE_URL` | 是 | 格式 `postgres://使用者:密碼@主機:埠/資料庫`，缺少時啟動即報錯 |
| `DEBUG` | 否 | 本機開發設為 `True`；正式環境不設定或設為 `False` |
| `SECRET_KEY` | 正式環境必填 | `DEBUG=False` 時缺少會報錯 |
| `ALLOWED_HOSTS` | 正式環境必填 | 以逗號分隔；`DEBUG=False` 時缺少會報錯，本機沒設時用 `127.0.0.1,localhost`；設成空的一律報錯 |
| `SECURE_HSTS_SECONDS` | 正式環境必填 | HSTS 秒數；`DEBUG=False` 時缺少會報錯，逐步拉長的時程見 `docs/roadmap.md`（ADR 0041） |
| `SITE_URL` | 正式環境必填 | 網站的正式網址，結尾不加斜線，例如 `https://tingpal.tw`；重測提醒信、Google 與 LINE 的回呼網址、小卡 QR code 都用它。本機要測 Google、LINE 或列印小卡時才設 |
| `RESEND_API_KEY` | 正式環境必填 | Resend 只能寄信的金鑰；本機不設，信印在終端機 |
| `DEFAULT_FROM_EMAIL` | 正式環境必填 | 寄件地址，例如 `noreply@tingpal.tw`；寄件人名稱「聽伴」由程式加上 |
| `GOOGLE_CLIENT_ID`、`GOOGLE_CLIENT_SECRET` | 否 | 沒設就沒有 Google 登入按鈕，其他功能照常；設定方式見本頁下方 |
| `LINE_CHANNEL_ID`、`LINE_CHANNEL_SECRET` | 否 | 沒設就沒有 LINE 登入按鈕；設了 `LINE_CHANNEL_ID` 卻沒設 `SITE_URL` 不會啟動 |
| `SENTRY_DSN` | 否 | 錯誤監控；沒設就不啟用 |

## MCP

- [公開 MCP 服務](mcp-service.md)記錄 VPS 服務、Nginx 轉發、限流與外部驗收方式。

## 備份與還原

- [收尾清單](closing-checklist.md)：Mac 自動拉備份的腳本與排程、刪手動備份、還原演練、外部監控與停機測試，本人照順序做（規格 #561）。
- [從備份還原資料庫](restore.md)：每年一次的還原演練，以及 VPS 整台壞掉時的順序。

## 排程

- [意見回饋 90 天清除](feedback-purge.md)：在 VPS 的 02:30 清除服務多加一行 `purge_feedback`，本人照順序做（規格 #633）。
- [重測提醒信 09:00 排程](retest-reminder-timer.md)：部署前確認 `SITE_URL`，再在 VPS 加每天台灣時間 09:00 跑 `send_retest_reminders` 的服務與 timer（`Persistent=true`），本人照順序做（規格 #656）。

## 搜尋引擎

- [Google Search Console](search-console.md)：用 DNS 紀錄驗證網站、提交 sitemap、檢查一個公開與一個不公開的頁面，本人照順序做（規格 #583）。

## Google 登入的環境變數（規格 #505）

放在 VPS 的 `.env`，改完重啟服務。三個都沒設時網站沒有 Google 按鈕，Google 的網址回 404，其他功能照常（本機開發不用設）。

| 變數 | 內容 |
|---|---|
| `GOOGLE_CLIENT_ID` | Google Auth Platform → 用戶端（Web application）的 Client ID |
| `GOOGLE_CLIENT_SECRET` | 同一個用戶端的 Client secret（只在建立時顯示一次） |
| `SITE_URL` | 網站的正式網址，結尾不加斜線，例如 `https://tingpal.tw`。正式環境沒設它網站不會啟動（重測提醒信的連結也用它，規格 #656）；本機開發不用設，除非要測 Google 登入 |

回呼網址由 `SITE_URL` 組成，不看請求的 Host 標頭。在 Google 後台「已授權的重新導向 URI」要填的就是：

- 正式站：`https://tingpal.tw/login/google/callback`
- 本機測試（另加）：`http://localhost:8001/login/google/callback`，這時 `SITE_URL=http://localhost:8001`

只要 `openid` 和 email 兩個範圍；「已授權的 JavaScript 來源」留空。

## LINE 登入的環境變數（規格 #506）

放在 VPS 的 `.env`，改完重啟服務。兩個都沒設時網站沒有 LINE 按鈕，LINE 的網址回 404，其他功能照常（本機開發不用設）。變數名稱照 LINE Developers 後台的叫法。

| 變數 | 內容 |
|---|---|
| `LINE_CHANNEL_ID` | LINE Developers → Provider → LINE Login 頻道 → Basic settings 的 Channel ID |
| `LINE_CHANNEL_SECRET` | 同一個頻道 Basic settings 的 Channel secret |
| `SITE_URL` | 跟 Google 共用同一個（見上）。有 `LINE_CHANNEL_ID` 卻沒設它，網站不會啟動 |

回呼網址同樣由 `SITE_URL` 組成。在頻道的「LINE Login」分頁 → Callback URL 要填的是：

- 正式站：`https://tingpal.tw/login/line/callback`
- 本機測試（另加一行）：`http://localhost:8001/login/line/callback`，這時 `SITE_URL=http://localhost:8001`

App types 只勾 Web app；OpenID Connect 的 Email address permission 不申請（網站只要 `openid` 這一個範圍）。Provider 建好之後不要換：同一個 LINE 使用者在不同 Provider 底下的代號不同，換了所有人的 LINE 登入都會認不出來。
