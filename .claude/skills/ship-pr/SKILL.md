---
name: ship-pr
description: 把做完、驗收過的分支送上線：檢查、推送、開 PR、設定 CI 通過後自動合併、看 main 的 CI 和部署、收尾。
disable-model-invocation: true
---

# 送上線

把目前分支從「已 commit」送到「已部署」。每一步做完才進下一步；卡住就停下，說清楚停在哪一步。
推送、開 PR、合併的規則以 `AGENTS.md` 的 Git 規則為準；這裡只排順序。

`gh` 指令一律帶 `--repo minuet878-prog/HearWell`（cwd 可能是之後會刪掉的 worktree）。

等 CI 依環境分兩種（第 6、7 步）：

- **終端機的 Claude Code（CLI）**：指令放背景跑到結束，等完成通知。
- **Claude 桌面 app**（有 `mcp__ccd_pr__*` 工具）：app 不讓代理自己反覆查 CI，背景等也不行。只查一次；還沒跑完就停下，回報停在哪一步。合併由 GitHub 自己做，不用等本人回來；本人之後回到對話時，再查合併和第 7 步的結果。

## 1. 起點

- 目前在功能分支，不是 `main`；`git status` 乾淨、`git diff --cached` 是空的（本人可能自己 `git add` 過）。
- `git fetch origin`，分支落後 `origin/main` 就 `git merge origin/main`（不 rebase：force push 被禁止），有衝突就解完再 commit。

完成條件：分支含有最新的 `origin/main`，工作區乾淨。

## 2. 只改文件的分支

`git diff --name-only origin/main...HEAD` 只有 `docs/`、`GLOSSARY.md` 時，改走 `python3 scripts/ship_docs.py "<PR 標題>" <PR 內文檔>`（放背景跑），它會推送、開 PR、等 CI、合併；跑完跳到第 7 步。

## 3. 本機檢查

依改到的檔案跑，每個指令的輸出寫進檔案、用 `rc=$?` 取結束碼：

- `ruff check .`、`ruff format --check .`
- `python manage.py test --settings=config.test_settings --parallel`
- 改到 `frontend/`：`npm test --prefix frontend`
- 改到模板、`frontend/` 或樣式：先 `npm run build --prefix frontend`，再跑整套 e2e（一次只跑一組，見 `AGENTS.md` 已知陷阱）
- 改到模板、`frontend/` 或樣式：再跑 `py313/bin/python scripts/visual_diff.py`（跟 e2e 錯開，不要同時跑），自己看過對照頁 `e2e-artifacts/visual-diff/branch-diff/gallery.html`；範圍外的畫面變了（特別是導覽列、頁尾）先查清楚

有失敗就照 `AGENTS.md`「遇到 bug」處理，修好重跑。

完成條件：每一項的結束碼都是 0，或本人看過失敗內容後說可以先送。

## 4. 推送、開 PR

- 先確認可以放行（`AGENTS.md` Git 規則「正式 PR 等於已放行」）：需要驗收的分支，本人要說過「驗收通過」，而且 `docs/verification/` 有驗收紀錄。還沒說就停在這裡，回報「等驗收」、要看的網址和位置，以及截圖對照頁的路徑。
- 分支已有 PR 時，先確認它是 OPEN（`gh pr view --json state`）；已關閉就停下問本人。
- 推送：`git push -u origin <分支>:<分支>`（worktree 的分支預設追蹤 `origin/main`，不寫目的地會推錯）。保留輸出裡的 `remote:` 訊息。
- 沒有 PR 就開：PR 說明照 `/mattpocock-skills:pr` 寫，繁體中文；關幾張票就寫幾行 `Closes #N`（一行只寫一張，寫在同一行只會關第一張）。
- 已有的 PR 是 draft 時，用 `gh pr ready <編號> --repo ...` 轉成正式 PR。

完成條件：PR 是 OPEN、不是 draft，最新 commit 已在 PR 上。

## 5. 設定自動合併

- 先 `git fetch origin`：`main` 又進了別的 PR，就先併進最新 `main`、推送。兩個各自綠燈的 PR 合在一起可能變紅（#839、#840），GitHub 不會要求分支跟上最新的 `main`。
- `gh pr merge <編號> --auto --merge --repo ...`。CSS 大小由 hook 在這時自動檢查。

完成條件：`gh pr view <編號> --json state,autoMergeRequest --repo ...` 的 `autoMergeRequest` 不是 null，或 PR 已經是 MERGED。

## 6. 等 CI 和合併

- CLI：`gh pr checks <編號> --watch --repo ...` 放背景跑，結束後確認 PR 已合併。
- 桌面 app：`mcp__ccd_pr__get_status` 讀 PR 的 CI；用 `mcp__ccd_pr__set_monitor` 開 Auto-fix，CI 失敗、衝突、審查留言時 app 會叫醒你，綠燈不會。
- 紅燈就找出根本原因、修好、推送，再等一輪。修正動到需要驗收的內容時，推送前先 `gh pr merge <編號> --disable-auto --repo ...`，等本人重新驗收，再回第 5 步。

完成條件：PR 狀態是 MERGED。

## 7. 合併後

- 看 `main` 上這個合併 commit 的 CI（`gh run list --commit <合併 commit> --repo ...`）；PR 綠不代表 `main` 綠。CLI 放背景等到結束，桌面 app 只查一次（見開頭）。
- CI 綠後看 deploy workflow 也成功，再 `curl -sI https://tingpal.tw` 確認回 200。
- `Closes` 的每張票逐張確認是 CLOSED。

完成條件：`main` 的 CI、部署都成功，正式網站回 200，每張票都已關閉。

## 8. 收尾

- 照 `AGENTS.md`「收尾」：roadmap、ADR、標籤、面試筆記。
- 移除這次的 worktree，`git branch -d <分支>`；刪不掉（hook 擋 `-D`）就把指令給本人。

## 回報

最後一段照順序列出每一站的結果：已 commit、已推送、PR 編號、CI、已合併、`main` 的 CI、已部署；沒走到的寫「未完成」和原因。
