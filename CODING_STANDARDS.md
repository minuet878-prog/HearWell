# 聽伴程式碼規範

給 `/code-review` 的 Standards 審查用（實作時也要遵守）。違反這裡的規則，審查一律列為「要修」。
能用 Ruff、測試或 CI 自動抓的規則，優先做成自動檢查，不要只寫在這裡。`screening/tests/test_standards.py` 另外檢查 model 改了有沒有附 migration。

## 安全

1. **所有查詢都要限定在 `request.user`**（view 與 API 都一樣）。這是 IDOR 防護（越權存取別人的資料），曾經出過漏洞。
   - API 要有「非本人資料回 404」的測試。
2. 新的 view 預設要登入；不需要登入的頁面要在規格裡寫明理由。
3. 密碼、金鑰、連線字串只放 `.env`，不寫進程式碼。
4. 真實個資與病人資料不進版控，也不寫進測試、範例或 log。測試一律用假資料。

## 計分與分級

5. **分級與計分只用規則式程式碼**。LLM 只能用在自然語言輸出，不能用在分類或計算。
6. **每個讀取分數的地方都走同一條計算路徑**（`Submission` 的計分方法），不要另寫一份聚合。API 由後端算好回傳，前端不重算。唯一例外是訪客結果：它不進資料庫（ADR 0055），只能用 `scores_from_answers` 從作答清單算；兩條路徑由 `test_result_from_answers.py` 的等值測試綁住，改計分時兩邊一起改。
7. **0 是合法分數，不能當「沒資料」的哨兵值**。空的 submission 要另外處理。
8. `Sum` 一律加 `default=0`（`test_standards.py` 自動檢查）。
9. **分級、建議與量表說明文字只從 `scoring.py` 或問卷定義（`screening/questionnaires/`，ADR 0005）產生**，模板和前端直接顯示，不手寫第二份（曾在報告裡同一句出現兩次）。問卷代碼字串（例如 `"hhie-s"`）也只寫在問卷定義裡，其他程式引用定義的 `CODE`（`test_standards.py` 自動檢查）。

## 資料完整性

10. FK 一律 `on_delete=PROTECT`；刪除帳號走 `User.delete_with_data()`。
11. 已上線的問卷題目、fixture、問卷定義的門檻（`thresholds`）不能直接改：要改題目就新增一個問卷定義（新 code），要改門檻先做規則版本號。

## 測試

12. 規格的每一條驗收條件至少對應一個測試，而且測試真的驗證了那一條。
13. 驗證行為寫進 `screening/tests/`，不要在 shell 對資料庫操作。
14. 跨檔借用別的測試類別要匯入整個檔案（`from screening.tests import test_pages`），不要直接匯入類別。
15. 會隨紀錄筆數變多的頁面與欄位（列表、下拉選單、報告）要有 `assertNumQueries` 測試：兩筆和多筆紀錄的查詢次數相同（曾出過 N+1 查詢）。

## 介面

16. 介面字級一律用 `rem`，不用 `px`（使用者多為 65 歲以上；`test_standards.py` 檢查 CSS 與模板）。
   - **小字規則**（#357）：要讀的字一律至少 1rem，包括讀圖必需的標籤（分數條級別與兩端、量表兩端、儀表刻度、圖例）、表單說明、聲明與提醒、選配路線的跳過原因與已記下的回答、導覽與分頁名稱。小於 1rem 只限兩組：
     - 出處類：出處、資料來源、查核日期、隱私權版本日期、紀錄分頁代號、HHIE-S、HHIA-S 結果頁的使用限制。
     - 負責人選過的小字：IOI-HA 圖內的縱軸數字與題目名（圖維持原樣）、聽力圖看語言香蕉區的圖內文字（跟著圖縮放，見 ADR 0040）、聽力圖「怎麼標記」示範圖的刻度數字（讀螢幕軟體跳過，重點是手指和符號；2026-11-16 選定）、診間小卡印在紙上的字（`pt`，10–12pt，紙不跟著瀏覽器字級變；列印頁螢幕上的預覽也照紙上的大小，不跟著字級放大；#678 設計圖 C，2026-11-17 選定，交叉審查後 2026-11-17 確認）。檢查把 `pt` 換算成 rem（1rem＝13.5pt），所以用 `pt` 寫的小字一樣會被擋。
   - 小字只能用 `test_standards.py` 的 `SOURCES`（出處類）和 `OWNER_KEPT`（負責人選過）列出的選擇器；其他選擇器設小於 1rem、或模板用 `text-sm`／`text-xs`，測試會擋下。`.source-note` 只給出處類用，不要借來縮小別的字。新增小字時，把選擇器加進對應的一組並寫明用途。
17. 無障礙是必需品：表單要有 `label`／`fieldset`／`legend`，文字對比要達標，操作不能只靠顏色區分。
18. 介面用語一律稱「您」。例外：量表題目照原文用詞（例如 HHIA-S 的「你」），改字等於改量表；替使用者擬好、由他傳給家人的訊息（例如「傳給他」的預設訊息，#655）照家人之間的稱呼用「你」。
    - 日期：完整日期一律寫成 `年/月/日`（2026/10/25，模板用 `|date:"Y/m/d"`），含時間時 `年/月/日 時:分`（`|date:"Y/m/d H:i"`）；不寫「10 月 25 日」「2026-10-25」。例外：圖表刻度可以只寫 月/日；給機器讀的屬性值（例如 `<time datetime>`）用 `Y-m-d`（`test_standards.py` 自動檢查模板，以及 Python 的 `strftime`、f-string 與 `format`）。
    - 欄位名稱後面不加冒號：表單繼承 `screening/forms.py` 的 `NoLabelSuffix`（關掉 Django 自動加的「：」），手寫的 `label`、`legend` 和段落標題也不加（`test_standards.py` 檢查每個表單，`test_accounts.py` 檢查表單頁面）。

## 範圍

19. 不加規格沒要求的功能、設定選項、抽象層、套件，不做無關的重構。
20. 選技術優先選主流、文件多的。

## 樣式

21. 樣式使用規則（[ADR 0008](docs/adr/0008-tailwind-css.md)、[ADR 0080](docs/adr/0080-frontend-css-split-font-weights-and-shell-bundle.md)）：重複元件與依資料拼接的 class 用有名字的 class，定義於 `frontend/src/styles/`（由 `frontend/src/site.css` 依層疊順序匯入）並引用主題值；只用一次的排版與間距直接寫 Tailwind，class 名稱寫完整以供建置掃描。
22. 動態效果照 [ADR 0006](docs/adr/0006-motion-rules.md)：自動播放的動畫只播一次、約 4 秒內停住；「減少動態效果」時不動、只變色；滑過效果只在有滑鼠的裝置出現；只有可點的卡片會浮起或下沉；按下時可點的卡片和按鈕縮到 97%，作答選項底色從左填滿，其他導覽項目只變色（[ADR 0092](docs/adr/0092-scroll-linked-glow-and-press-shrink.md)）；鍵盤焦點不位移（例外：手機底部分頁列往下捲隱藏、往上捲出現，「減少動態效果」時永遠顯示，見 [ADR 0045](docs/adr/0045-translucent-tab-bar-hides-on-scroll.md)；家人專區佩戴步驟的 12 張線條圖按「看動作」才播、只播一次、約 2.4 秒，「減少動態效果」時沒有按鈕；聽力圖「怎麼標記」的示範按「看示範」才播、只播一次、約 2 秒，「減少動態效果」時整塊不出現，見 [ADR 0060](docs/adr/0060-wearing-drawings-play-on-tap-once.md)）；平面區塊本身沒有滑過與按下效果（裡面的按鈕、連結照各自的規則）。進場動畫照 [ADR 0077](docs/adr/0077-play-once-entrance-animations.md)（蓋章、倒數半圓併入，[ADR 0075](docs/adr/0075-stamp-and-countdown-ring-animations.md)）：每個東西只播一次、總長約 2 秒內、不循環，捲到才播（`data-play-in-view`），捲走再捲回來不重播；「減少動態效果」時不動，直接是最後的樣子。分數直接顯示最後的值，不往上跑；只有天數（倒數的「還有 N 天」）從 0 往上跑，讀螢幕軟體直接讀到最後的值；儀表和折線畫一次。按下回饋照 [ADR 0092](docs/adr/0092-scroll-linked-glow-and-press-shrink.md)，分頁列選中的藍色膠囊滑到點的那格，換分頁時中間內容先淡出再淡入。捲動連動效果（頁首光暈、閱讀進度線）跟著捲動位置走，只能變淡、變色或變長短，不移位，見 ADR 0092。我的選配指引的儀表條捲到時從 0 填滿，旁邊的數字一直是最後的值，見 [ADR 0029](docs/adr/0029-scroll-aware-motion.md)。
23. 顏色照 [ADR 0007](docs/adr/0007-level-colors-reserved.md)：綠、橘、紅只用在分級和成功／警告／錯誤文字，裝飾一律用藍色系；例外是會刪除資料或讓分享失效的按鈕（紅）、聽力圖右耳（紅）、助聽器的右耳記號（紅，[ADR 0058](docs/adr/0058-hearing-aid-left-right-marks-red-and-blue.md)）、遮蔽開關開啟時（橘）、剛完成的那一刻（綠，[ADR 0028](docs/adr/0028-button-feedback-motion.md)）、照顧旅程的「已完成」印章（朱紅 `--color-stamp` #b3261e，靠印章形狀和「已完成」三個字跟右耳的紅分開，[ADR 0075](docs/adr/0075-stamp-and-countdown-ring-animations.md)）。

## 健康資料

24. 健康資料頁面（`GLOSSARY.md`）一律禁止瀏覽器快取，共用電腦登出後按上一頁才看不到。需要登入的頁面加 `@health_data_page`；確定沒有健康資料的，列進 `test_standards.py` 的 `NO_HEALTH_DATA` 並寫明理由；兩邊都沒有，`test_standards.py` 會失敗。不用登入就看得到的家人分享頁、只在登入時顯示紀錄的首頁，在 view 裡用 `add_never_cache_headers`，各有頁面測試守住。
