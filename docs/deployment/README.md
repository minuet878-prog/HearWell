# 部署參考

[回文件首頁](../README.md)

- 正式環境與常用操作：見專案 [README](../../README.md)。
- 舊決策：[部署與環境](../decisions/deploy.md)。
- 本機私有 VPS 筆記已歸檔至本目錄的 `vpsdeploy.md`，延續不進版控；其他環境若沒有此檔，屬正常情況。

本目錄整理操作參考，不代表可以自行啟動、停止或修改服務；實際操作仍依專案工作指引及本人授權。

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
