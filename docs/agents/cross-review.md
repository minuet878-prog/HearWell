# 交叉審查怎麼叫

[回代理工作設定](README.md)

做到第 4b 步、要在背景叫審查代理時讀這份。誰審、何時必做、結果怎麼處理，以根目錄 `AGENTS.md` 為準。

## 準備

1. 分支上的改動都已 commit：審查看的是 `main...HEAD`。
2. 規格 issue 先存成檔，交給審查代理讀：`gh issue view <編號> > <暫存資料夾>/spec-<編號>.md`。審查代理的沙箱可能連不上網路，叫不了 `gh`。
3. `<資料夾>` 是分支所在的資料夾；在 worktree 工作就填 worktree 的路徑。

## 指令

交辦寫成檔案，再用一支腳本放背景同時叫 Codex 和 Gemini，各寫一個結果檔：

```
python3 scripts/cross_review.py <資料夾> <暫存資料夾>/brief.txt <暫存資料夾> [檔名前綴]
```

- 結果在 `<暫存資料夾>/review-codex.md`、`review-gemini.md`（複核時前綴改成 `recheck`，避免蓋掉第一輪）。腳本最後會印出兩邊的結束碼與結果檔大小；審查前後 `git status` 不同時會提醒。
- 腳本處理掉兩個背景模式會卡住的地方（2026-12-02 #794 踩過）：
  - Codex 會把標準輸入接在交辦後面，標準輸入沒關就一直等：腳本接 `/dev/null`。
  - agy 不能在背景跳出權限詢問，不在允許清單的讀檔和指令一律拒絕：腳本每次產生一份只准讀資料夾、技能目錄、只准唯讀指令（`git diff`、`git log`、`cat`……）的設定檔，用 `--settings` 只在這次生效，並在交辦後面列出可用的指令、要求一次只跑一個（允許清單比對整行指令；agy 跑到清單外的指令常常整次沒有輸出）。結果檔是空的也算失敗。
- 腳本先找 PATH 上的 `codex`，找不到才用 ChatGPT.app 裡附的那支；`-s read-only` 是唯讀沙箱；agy 用 `--mode plan`，只規劃、不改檔。
- Claude Code 當審查者（還沒試過）：`cd <資料夾> && claude -p --permission-mode plan "<交辦>" < /dev/null > <暫存資料夾>/review-claude.md`。

## 交辦範本

第一次審查：

```
Cross-review, read-only: leave every file, commit, and remote untouched.
Run the Matt Pocock code-review skill with base `main`.
Spec: <暫存資料夾>/spec-<編號>.md. Standards: CODING_STANDARDS.md.
Read only the diff, the spec, and the standards; skip docs/verification/ and any self-review notes.
Spec axis: for every acceptance criterion, cite the test assertion that proves it as file:line.
A missing assertion, or one that does not really prove the criterion, is a finding.
Write the report in Traditional Chinese. Label each finding 要修 or 建議, with file:line and the reason.
```

複核：

```
Re-check, read-only: leave every file, commit, and remote untouched.
Base `main`. Re-check only these items, which the implementer says are fixed:
<逐項貼上>
For each item answer 已修好 or 仍要修, with file:line. Write in Traditional Chinese.
```

## 已知狀況

- 2026-11-24 試跑：Codex 和 agy 都在背景模式讀得到 `AGENTS.md` 和 code-review 技能，跑完沒有改到檔案。
- 2026-12-02 #794 完整跑過兩輪：Codex 卡在等標準輸入、agy 被權限擋，照上面的做法重跑後兩邊都產出報告；這兩個做法收進 `scripts/cross_review.py`。
