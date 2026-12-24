# 額度快滿時交棒給 Gemini

[回代理工作設定](README.md)

## 怎麼觸發

- **自動**：本機全域裝了 `quota-handoff` mod（`~/.claude/mods/quota-handoff/`，不在 repo 裡）。5 小時或 7 天額度用到 90% 時，它會在對話裡送一則「[額度提醒]」，每條 Claude 對話各自收到一次（同一個額度週期不重複）：有進行中工作的對話照下面的步驟交棒，沒有的只回一句不交棒。
- **手動**：本人在對話裡打「交棒」。
- **保底**：額度已經用完、回合中斷時，全域的 `StopFailure` hook（`~/.claude/hooks/quota-stopfailure.sh`）會把分支、沒 commit 的檔案和 Claude 最後一則訊息存到 `.claude/handoff-auto-<分支>.md`，並跳 Mac 通知。這時 Claude 已經停了，要由本人在 T3 開一條 Gemini 對話，請它讀這份檔、照下面第 4 步的交辦內容接手。

## Claude 收到「交棒」後

1. 手上的改動先停在能交接的地方：改到一半的檔案不用硬做完，但要在交接檔寫清楚停在哪。
2. 功能分支上已完成的部分照平常規則 commit（commit 前先看暫存區）；不 push、不開 PR。
3. 寫交接檔 `.claude/handoff-<分支>.md`（分支名稱裡的 `/` 換成 `-`；`.gitignore` 已忽略，不進版控），內容：
   - 分支名稱、資料夾（在 worktree 就寫 worktree 路徑）、規格 issue 編號
   - 目前在工作流程第幾步（`AGENTS.md` 的步驟表）
   - 做完了什麼、還沒做什麼（逐條）、下一步具體要做什麼
   - 本人這次已經做的決定（還沒寫回規格的要列出來）
   - 沒 commit 的改動、跑到一半的測試或背景工作、已知問題
4. 開一條 Gemini 新對話，做法看 Claude 在哪裡跑：
   - **在 T3 Code**（有 `t3_thread_launch` 工具）：用它開，provider `antigravity`、model `gemini-4-neon`、資料夾同上，標題寫「交棒：<工作名稱>」。
   - **在 Claude 桌面版或終端機**（沒有這個工具）：用 `t3` 指令開在 T3，`t3 thread start /Users/huangweizhe/HearWell - --title '交棒：<工作名稱>' --provider antigravity --model gemini-4-neon < <交辦內容的暫存檔>`。T3 要先開著。不加 `--worktree`（那會另開新的 worktree），資料夾靠交辦內容第二行指定。
   - T3 開不成時，照本機的 `~/.claude/handoff-to-gemini.md`（不在 repo 裡）操作 Antigravity App。
   - 都開不成時，回報交接檔路徑和可以直接貼的交辦內容，請本人自己開。

   交辦內容（`<folder>` 換成第 3 步寫的資料夾完整路徑）：

   ```
   You are taking over from Claude Code, which ran out of quota.
   Work only in <folder>. All paths below are relative to it.
   Read AGENTS.md first and follow it; reply to the owner in Traditional Chinese.
   Then read .claude/handoff-<branch>.md and continue from "next step".
   Do not push, open PRs, or merge without asking the owner.
   Steps marked ★ in AGENTS.md can only be started by the owner typing the command; ask the owner when you reach one.
   ```

5. 回報新對話的連結（沒有連結時寫專案和對話名稱），本人之後在那條對話跟 Gemini 講話。

## 換回 Claude

額度恢復後本人想換回來時，請 Gemini 照同樣格式更新 `.claude/handoff-<分支>.md`，再開一條 Claude 對話讀它接手。
