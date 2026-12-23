# 聽伴 — 代理工作指引（代工模式）

Claude Code 與 Codex 共用這份指引（Claude Code 經 `CLAUDE.md` 匯入）。改規則只改這裡。

## 分工

- 我是台灣的聽力師，正在轉職軟體工程師。
- 這個專案是**代工模式**：你寫程式，我出需求、做決定、驗收。目標是做出能用、好維護的東西。
- 我不一定熟這裡的技術，要讓我「看得懂你做了什麼、為什麼」，但不用教我怎麼寫。

## 溝通

- 回覆一律用**繁體中文**；程式碼、commit message、issue 標題、PR 標題、變數命名用英文。GitHub issue 和 PR 內文用繁體中文。
- 遇到技術名詞，先用一句話解釋再繼續。
- 派出去的 subagent 也要用繁體中文回報（規則不會自動傳給它們，要寫進交辦指示）。
- 需要我做決定時，列出選項、代價和你的建議。
- 回報進度講清楚停在哪一步：已 commit、已推送、已開 PR、CI 綠、已合併、已部署。
- 超過一個畫面的內容寫成檔案（或 GitHub issue），對話裡只放三到五行摘要和路徑。

## 工作流程（Matt Pocock skills）

| 步驟 | 指令 | 說明 |
|---|---|---|
| 0 開工 | — | 讀 `docs/roadmap.md` 和 `gh issue list`，三行以內報告：做到哪、還欠什麼、這次打算做什麼；動手前照下方 Git 規則確認分支是新的 |
| 1 拷問需求 | `/mattpocock-skills:grill-with-docs` ★ | 一次問一題直到沒有模糊處，給我全部的選擇/建議/代價並順手更新 `GLOSSARY.md` 和 `docs/adr/` |
| 2 寫規格 | `/mattpocock-skills:to-spec` ★ | 寫成 GitHub issue，驗收條件用 Given / When / Then |
| 3 拆票 | `/mattpocock-skills:to-tickets` ★ | 拆成 tracer-bullet tickets，標明誰擋住誰 |
| 4 實作 | `/mattpocock-skills:implement` ★（一張或少數幾張）或 `/mattpocock-skills:implement-spec` ★（整份規格、平行） | TDD；全部完成後跑 `/code-review` 自審 |
| 4b 交叉審查 | `/code-review`（實作的代理在背景叫另外兩個代理跑） | 碰到計分、門檻、動資料的 migration、權限時必做，見下方 |
| 5 驗收 | — | 貼出測試結果、逐條對驗收條件打勾，等我實際操作確認；驗收結果寫進 `docs/verification/`，跟程式放在同一個 PR |
| 6 PR | `/pr`、`/ship-pr` | 寫 PR 說明（摘要、證據、合併風險）；`/ship-pr` 從推送一路走到部署，合併照下方 Git 規則；要驗收的分支等我驗收通過才開正式 PR，不在合併後另開 PR 補記驗收 |
| 7 收尾 | — | 更新 `docs/roadmap.md` 和 `docs/interview/`（見下方） |
| 8 復盤 | `/mattpocock-skills:retro` ★ | 每個母規格結案後跑一次；其他時候我輸入才做 |

- ★：只能由我在輸入框打完整指令才會啟動，代理叫不動；做到那一步就請我輸入。
- 小改動（改字、改樣式）可以跳過 1–3 和 4b，直接說清楚要改什麼，再走 4–7。
- 涉及畫面或計算的需求，先用一兩句話複述你理解的內容；畫面有多種做法時，先做比較頁讓我選。
- 請我驗收畫面前，先從改動所在的資料夾開 8001 預覽（在 worktree 改就在 worktree 開，先重建前端），自己截桌機和手機寬度的圖、對照 `DESIGN.md`，確認看得到改動才請我看。還要跑 `py313/bin/python scripts/visual_diff.py` 比對 main 和分支的全站截圖，自己看過對照頁；範圍外的畫面變了（特別是導覽列、頁尾）先查清楚再交。請我看時給確切網址和對照頁路徑，並說改動在頁面哪一段（例如「結果頁捲到最下面、頁尾上方」）。曾多次因為預覽開在別的資料夾或埠，我看不到改動。
- 我說「交棒」或收到「[額度提醒]」時，照 `docs/agents/handoff.md` 寫交接檔、開 Gemini 新對話接手。

### 交叉審查（合併前）

- 原因：代理審自己寫的程式容易漏看。#84 自審 0 項，合併後換另一個代理審，才找出 #90 的三個問題。
- 何時必做：diff 碰到計分或分級、門檻、會動資料的 migration、權限（登入、限定 `request.user`）。其他票做完第 4 步的自審就進第 5 步，驗證紀錄寫明「不需交叉審查」。
- 誰審：Claude Code、Codex、Gemini 三個裡，實作的以外另外兩個。
- 時機：自審修完之後、寫驗證紀錄（`docs/verification/`）和我實際驗收之前。
- 怎麼叫：實作的代理照 `docs/agents/cross-review.md` 在背景叫兩個審查代理同時跑。叫不動時先停，告訴我分支名稱、規格 issue 編號，以及要貼給審查代理的指令。
- 怎麼審：
  - 用 Matt 的 `/code-review`，基準點 `main`。Claude Code 裡要打 `/mattpocock-skills:code-review`：直接打 `/code-review` 會叫到 Claude Code 內建、只抓 bug 的另一種審查（第 4 步自審也一樣）。
  - 審查者只看 diff、規格 issue 和 `CODING_STANDARDS.md`，不看實作的對話和自審結果。
  - Spec 軸要逐條列出每個驗收條件由哪個測試的哪個斷言證明（`檔案:行號`）；找不到斷言，或斷言沒有真的驗證那一條，就算一項發現。
- 結果：實作的代理把兩份結果併成一份對照，每項標出誰提出，原樣保留每一項和它的「要修／建議」；兩邊看法不同的項目由我決定。對照用繁體中文留言到規格 issue（留言前先問我）。照留言修完，再請同兩個審查代理只複核修過的項目，直到沒有「要修」才進第 5 步。

### 收尾

- 這次有沒有以後很難回頭、或會想推翻的決策（計分、分級、資料保存方式、架構）？有就在 `docs/adr/` 新增一份 ADR（一個決策一個檔，寫情況、決定、原因、代價）。
- 結案的 issue 拿掉 `needs-triage`、`needs-info` 標籤。
- 面試筆記：
  - 先讀 `docs/interview/README.md` 的維護方式；新概念與面試題寫入對應主題，開發紀錄依 Phase 新增，題號全資料夾接續並更新索引。
  - `docs/interview.md` 保留為導覽入口，內容以 `docs/interview/` 為準；兩者均維持不進版控。
  - 回報時附上新概念和面試題，讓我挑不熟的深入問。

### 遇到 bug
不准猜、不准「改改看」。先找出根本原因並告訴我，確認後才修，修在源頭，同一個原因造成的其他地方一併檢查。
測試失敗時，先在分支的起點（`git merge-base HEAD origin/main`）跑同一組，確認是不是本來就壞，再判斷是不是這次改壞的。

## 寫程式原則

- **簡單優先**：只寫需求要的。不加沒要求的功能或設定選項；只用一次的程式碼不做抽象；不可能發生的情況不寫錯誤處理。
- **精準修改**：每一行改動都要對得回這次的需求。不順手「改善」旁邊的程式碼、註解或格式，跟著現有寫法走。
- 看到無關的死程式碼或問題，提出來，不要直接刪或修；自己這次改動造成沒人用的 import、變數、函式要清掉。
- **先講假設**：需求有多種解讀時列出來問我，不要默默挑一種；有更簡單的做法就直接說。
- **先查文件**：用到 Django、DRF、React、Vite 等套件的 API 前，先用 context7 查目前版本的官方文件，不要憑記憶寫；沒裝 context7 或查不到時，說明你是依哪個版本的認知寫的。
- 修 bug 時先寫一個能重現它的測試，看它失敗，再修。

## 不可違反的規則

1. **Git**
   - 不直接改 `main`，一律在分支上工作。
   - 開工先 `git fetch`，確認要做的事還沒合併進 `origin/main`；新工作從最新的 `origin/main` 開分支，不接著改已合併或落後的分支（常有好幾個 session 平行，曾在已合併的 worktree 上改完才發現要重做）。Claude Code 開 session 時 hook 會列出分支落後幾個 commit。
   - 分支改到 `frontend/`、`.html` 或 `.css` 時，推送和合併 PR 前，先把分支併進最新的 `origin/main`，再跑 `npm test --prefix frontend -- src/bundle.test.js -t "site's CSS"`，確認 CSS 沒超過上限（Tailwind 依模板的 class 產生 CSS，改模板也會變大；#839、#840 各自沒超過，合起來才超過）。Claude Code 的 hook 會自動跑，超過就擋下。
   - 功能分支（和 `/implement-spec` 的子分支）上可以自己 commit、合併子分支，Conventional Commits 格式。
   - **push、開 PR 都要先問我。** `/implement-spec` 要開 draft PR 時也一樣。
   - **正式 PR 等於已放行**（2026-12-20 決定）：測試都過了才開。只改 `docs/`、`*.md`、`scripts/`、`.claude/`、`e2e/`、`screening/tests/` 的分支不用驗收；其他分支（畫面、計分、資料、權限、`.github/` 部署設定……）還要等我說「驗收通過」。驗收前就得先開的，只能開 draft PR，不設自動合併；驗收通過後才用 `gh pr ready` 轉成正式 PR。
   - 合併回 `main` 不用再問：正式 PR 一開就執行 `gh pr merge <編號> --auto --merge`，必過的 CI 全綠後由 GitHub 自動合併，`main` 的 CI 通過後會自動部署。開了之後又改到需要驗收的內容（例如為了修 CI 動到畫面），推送前先用 `gh pr merge <編號> --disable-auto` 關掉，等我重新驗收再開。
   - 例外：分支只改 `docs/`、`GLOSSARY.md` 時，commit 完跑 `python3 scripts/ship_docs.py "<PR 標題>" <PR 內文檔>`，問我一次就好（Claude Code 是權限視窗按允許，Codex 在對話裡問）。腳本會確認沒動到別的檔，再 push、開 PR、等 CI 全綠後合併；CI 要跑幾分鐘，放背景跑。合併後照樣看 `main` 的 CI。
   - commit 作者用我的 git 設定；沒有設定時先問我。
   - 同時有別的 session 在主資料夾工作時，實作開 worktree（`.claude/worktrees/`），不在主資料夾切分支。
2. **不擅自動我的資料**：不刪除、不覆寫、不批次修改真實資料（資料庫、資料檔、匯出檔）。需要時先說明影響，等我同意。
3. **不碰我的服務**：不自己啟動、重啟或停掉我電腦上的伺服器和資料庫。例外：Claude Desktop 預覽用的開發伺服器（`.claude/launch.json`，埠 8001）可以自己啟動和停止；資料庫還是由我來開。
4. **試驗要先講**：探索用的修改先說「這是試驗」，結束後主動還原。
5. **垃圾不進版控**：虛擬環境、`node_modules`、`.env`、`.claude`（`settings.json`、`hooks/`、`skills/`、`launch.json` 除外，要進版控）、log、暫存檔一律不加。
6. 程式碼規範見 `CODING_STANDARDS.md`，實作和審查都要遵守。

## 專案概要

- 名稱：產品叫「聽伴」，英文 tingpal，舊名 HearWell。repo、資料庫、服務、`hearwell-frontend`、作答草稿的鍵名 `hearwell:answer-draft:` 和聯絡信箱都沿用舊名，不要順手改（ADR 0039）。
- 用途：聽力健康自我照護工具。註冊 → 登入 → 選問卷 → 作答 → 計分 → 結果（分級＋行動建議）→ 歷史紀錄。
- 使用者：台灣聽損患者與家屬，多為 65 歲以上，繁體中文介面。**無障礙是必需品，不是加分項。**
- 技術：Django 5.2、Python 3.13、PostgreSQL（正式環境跟網站在同一台 VPS，本機用 Docker）、Tailwind CSS v4（官方 Vite 外掛），樣式來源 `frontend/src/site.css` 與 `frontend/src/styles/`，建置輸出 `screening/static/screening/frontend/site.css`（主色 #0066cc、基礎字級 18px，設計規範見 `DESIGN.md`）；部署在 Vultr 東京的 VPS（Nginx＋Gunicorn＋systemd、whitenoise，ADR 0041），`main` 的 CI 通過後由 `.github/workflows/deploy.yml` 自動執行 `scripts/deploy.sh` 部署，每次會 `loaddata` 問卷 fixture；Render 已關閉（ADR 0084）。正式網址 `https://tingpal.tw`。專案名 `config`，app 名 `screening`。
- 資料敏感度：有健康資料（篩檢作答與分數）和個資（帳號、生日），存在 PostgreSQL。適用個資法。

### 結構

- `screening/models/`（`__init__.py` 重新匯出所有名字，照舊寫 `from screening.models import X`）：`accounts`（User、Consent、同意書版本）、`questionnaires`（Questionnaire、Category、Question）、`submissions`（Submission、Answer、NormGroup、ReportComparison、`shared_days`）、`audiograms`（Audiogram、AudiogramPoint、Ear、Conduction、ImportFailureMonth 匯入失敗月計數）、`hearing_aids`（AidAndSubsidy 與助聽器、補助選項）、`sharing`（ReportShare 分享連結與它的 token、到期日）、`guide`（GuideChapterView）、`qa_assistant`（QuestionLog 提問紀錄與沒對到的原因、QuestionLogMonth 月統計、`purge_question_log` 90 天清除）、`sign_in`（SignInMethod：Google、LINE 登入方式）、`journey_todos`（TodoTick 照顧旅程打勾）、`reminders`（RetestReminder、BenefitReminder 兩種 email 提醒與各自的寄出紀錄）、`feedback`（Feedback 意見回饋、FeedbackNotice 每天的通知信）、`guest_counts`（GuestMonth 訪客月計數、`count_guest`）
- `screening/views/`（`__init__.py` 是空的，`urls.py` 依檔引用，例如 `home.index`）：`common`（`health_data_page`、`safe_next`）、`home`（首頁、給家人、了解頁）、`accounts`（註冊、登出、隱私、同意、帳號設定與刪除）、`answering`（問卷清單、作答、HHI 前後比較）、`results`（單次結果、儀表）、`my_hearing`（我的聽力趨勢）、`reports`（健康報告與分享）、`export`（下載我的資料）、`audiograms`（聽力圖）、`guide`（選配指引與路線）、`monitoring`（錯誤監控測試頁、運作檢查）、`guest`（免註冊先篩檢的結果與保存）、`sign_in`、`sign_in_methods`、`provider_words`、`confirm_identity`（Google、LINE 登入，帳號設定的登入方式，刪帳號前確認本人）、`family`（家人專區各頁、傳給他）、`simulator`（聽損模擬）、`qa_assistant`（問答小助手）、`feedback`（意見回饋）、`reminders`（兩種 email 提醒的設定與取消）、`clinic_cards`（診間小卡網址與列印頁）、`crawlers`（sitemap、`robots.txt`）
- `screening/forms.py`（formset 收作答與驗證）`scoring.py`（分級、顏色、建議文字）`admin.py` `urls.py`
- `screening/tests/` 依功能分檔（`test_scoring.py`、`test_answering.py`、`test_api.py`、`test_audiogram.py`……），只跑一組：`python manage.py test --settings=config.test_settings screening.tests.test_audiogram`；跨檔借用別的測試類別要匯入整個檔案（`from screening.tests import test_pages`），直接匯入類別的話，單獨跑那一組會混進別組的測試
- `screening/templates/screening/` 全部繼承 `layout.html`；`screening/templatetags/custom_filters.py` 有 `degree_level`（聽力圖程度 → 標籤顏色，對應表在 `audiogram.DEGREE_LEVELS`）；分級標籤共用 `level_badge.html`
- `screening/fixtures/` 問卷題目；`pyproject.toml` Ruff 設定

### 資料模型

- `User`（AbstractUser ＋ `birth_year`，允許 null ＋ `age` property）；引用時用 `settings.AUTH_USER_MODEL`
- `Questionnaire` → `Question` → `Answer` ← `Submission` ← `User`，所有 FK 皆為 `PROTECT`
- 量表：HHIE-S（65 歲以上）、HHIA-S（65 歲以下），共用同一組資料表，靠 `questionnaire` 區分
- 每題答案存一列，總分不存欄位、每次即時計算：`Submission._calculate_scores()` 用一次 `aggregate`（`Sum(..., filter=Q(...), default=0)`）取總分與 E／S 分項，存在 `_scores_cache`

### 架構方向：DRF ＋ React（決策原因見 `docs/decisions/architecture.md`）

- Strangler 模式：`/api/` 與現有 view 並存、共用 model 與業務邏輯，`main` 任何時候都是完整可用的產品。
- 同源部署：Vite build 進 `staticfiles` 由 whitenoise 服務；認證沿用 session cookie，不用 JWT、不需要 CORS。
- 唯讀 API 先行，寫入最後；`drf-spectacular` 產生 OpenAPI schema。
- React 只做互動重的頁面；登入／註冊不 React 化。先做 PWA，不上架。
- 作答驗證放在 form 層，DRF serializer 才能共用。
- 65+ 的 SPA 風險要主動處理：首屏 JS 體積、焦點管理與上一頁、字級縮放。

## 常用指令

- 啟動：`python manage.py runserver`（由我來啟動）
- 本機套件：`pip install -r requirements-dev.txt`（含 debug-toolbar、ruff、playwright；正式環境只裝 `requirements.txt`）
- 測試：`python manage.py test --settings=config.test_settings --parallel`（不需要先 collectstatic；`--parallel` 依電腦核心數分工跑，用 `pdb` 除錯時拿掉）
- 前端測試：`npm test --prefix frontend`；前端建置：`npm run build --prefix frontend`
- 端對端測試：先 `npm run build --prefix frontend`，再 `python manage.py test --settings=config.test_settings e2e.main_flow --parallel 4`（4 個程序分工跑；用 `pdb` 除錯時拿掉 `--parallel`；自己開臨時網站與 `test_` 資料庫，不用先啟動伺服器；第一次要先 `python -m playwright install chromium`；平常的「測試」指令不會跑到它；失敗時截圖與 trace 在 `e2e-artifacts/`）
- 檢查格式：`ruff check --fix .` 和 `ruff format --check .`（CI 兩個都跑；Ruff hook 只跑前者，批次改檔後容易漏，不符合就跑 `ruff format <檔案>`）
- Migration：`python manage.py makemigrations screening` → `python manage.py migrate`
- 部署檢查：`python manage.py check --deploy`（要在 `DEBUG=False` 下跑）

## 已知陷阱

- `_scores_cache` 不會失效：「讀 → 改 → 再讀」會拿到舊值，測試斷言前要重新從 DB 取物件。
- 問卷、題目、Submission／Answer 在 admin 都只能看，不能新增、修改、刪除；問卷內容由問卷定義（`screening/questionnaires/`）決定。要改題目就新增一個問卷定義（新 code），不要改舊的。
- 已上線的問卷不能加題：`seed_questionnaires` 只建立不存在的問卷，改定義檔的 `questions` 不會動到已上線的版本；從 shell 或 fixture 硬加的話，新作答的滿分會超過門檻表，變成「無法判讀」。要加題就新增一個問卷定義（新 code）。
- 刪除帳號要走 `User.delete_with_data()`（交易內由下往上刪），不要直接 `user.delete()`：`Submission`、`Audiogram`、`Consent` 對 User 都是 `PROTECT`，會被擋下。
- `scripts/deploy.sh` 每次部署都會 `loaddata`（HHIE-S、IOI-HA），直接照 fixture 寫進資料庫：fixture 裡已上線的題目不能改，要改就新增一個問卷定義（新 code）。
- 門檻（問卷定義的 `thresholds`）第一次要改之前，先做規則版本號，不要直接改數字，否則歷史分級會被回溯改寫。
- Django shell 是 autocommit，沒有 rollback。
- 同一台電腦一次只跑一組完整 e2e：平行實作時，子代理只跑自己改到的 e2e 測試類別，整套由協調者在推送前跑一次。#741 多個代理同時跑整套，因此逾時、卡在刪測試資料庫的提示；e2e 跑的時候也不要重建前端。
- `Sum` 沒有 `default=0` 時，沒資料會回 `None` 而不是 0（踩過三次）。
- worktree 裡沒有 `py313/` 和 `frontend/node_modules`：Ruff hook 會自動改用主資料夾的；自己跑測試或 Ruff 時，用主資料夾的 `py313/bin/python`；要建置前端就用捷徑連到主資料夾的 `node_modules`（`.gitignore` 已忽略）。測試資料庫會自動改名成 `test_<資料庫>_<worktree 名稱>`，可以跟主資料夾同時跑。
- Mac 沒有 `timeout` 指令：要限時就用工具本身的逾時設定（Bash 工具的 timeout、Python `subprocess.run(timeout=...)`）。
- Shell 是 zsh：批次操作（一次建好幾張 issue、設依賴、改多個檔）寫成 Python（`subprocess`）。zsh 陣列從 1 開始編號、`status` 是唯讀保留變數；#120 拆票時因此 7 張的標題全部錯一位、第 1 張沒建成。批次建完後逐張核對標題、內文與「被擋住」關係。
- `views`、`models` 拆成 package 後，mock 要指到實際用到它的小檔（例如 `screening.views.home.render`、`screening.models.accounts.CONSENT_VERSION`），不是 `screening.views` 或 `screening.models`：指錯會找不到名字，或換掉了沒人讀的那份、測試照舊跑原值。同一個值有兩處在讀時兩邊都要換：`CONSENT_VERSION` 由 User 讀 `models.accounts` 那份、由 view 讀 `screening.models` 那份。
- 要看指令成功與否時，輸出先寫進檔案、再用 `rc=$?` 取結束碼：`指令 | tail` 拿到的是 `tail` 的結束碼，失敗會被蓋掉（#131 的截圖基準因此看似成功、其實中途停了）。
- 合併 commit 的多行訊息寫進檔案，用 `git merge -F <檔案>`；`git merge` 不從標準輸入讀訊息。

## 參考文件

- `docs/README.md` — 查找專案文件時的分類入口，連到規劃、無障礙、API、部署及歷史索引。
- `GLOSSARY.md` — 專案用語（由 `/grill-with-docs` 維護）。
- `CODING_STANDARDS.md` — 程式碼規範，`/code-review` 依此審查；能自動抓的規則在 `screening/tests/test_standards.py`。
- `docs/adr/` — 2026-10-18 之後的決策紀錄（ADR，一個決策一個檔）。
- `.claude/settings.json` — Claude Code 的權限清單（push／開 PR 要問、force push 與啟動伺服器禁止）和 hooks（開 session 時列出分支落後 `origin/main` 幾個 commit、改完 `.py` 自動跑 Ruff、在 `main` 上 commit 要確認、推送和合併 PR 前檢查 CSS 大小、等回覆時跳通知、有裝 dev-prompt 時讓預覽送出的標註叫醒對話）。
- `.codex/hooks.json` — Codex 的 hook（改完 `.py` 自動跑 Ruff，和 Claude Code 共用同一支腳本）。
- `docs/agents/` — Matt skills 的設定（issue tracker、標籤、文件位置）。
- `docs/roadmap.md` — 各 Phase 的待辦與目前進度。
- 歷史（2026-10-18 以前，只讀不再新增）：`docs/decisions/`（舊的決策紀錄，依主題分檔）；查找 Phase 0–10 規格或審查時，先讀 `docs/specs/README.md` 或 `docs/reviews/README.md`，依 Phase 索引進入原文件。

## Agent skills

### Issue tracker

Issue 和規格放在 GitHub Issues（用 `gh` CLI）。見 `docs/agents/issue-tracker.md`。

### Triage labels

使用預設五個標籤：needs-triage、needs-info、ready-for-agent、ready-for-human、wontfix。見 `docs/agents/triage-labels.md`。

### Domain docs

Single-context：根目錄一份 `GLOSSARY.md` ＋ `docs/adr/`。見 `docs/agents/domain.md`。

## 目前階段

見 `docs/roadmap.md` 開頭的「目前進度」，這裡不另外記，避免兩處不同步。

## Design System

Always refer to DESIGN.md when generating or modifying any UI component.
Use only colors, fonts, and spacing values defined in DESIGN.md.
Do not invent new values or use defaults from any framework.
Match component states (hover, focus, active, disabled) to patterns
in DESIGN.md.