# 刪除單筆問卷紀錄（#794，票 #795–#799）

日期：2026-12-02。分支：`feat/794-delete-record`（已合入 origin/main `b1cd3118`）。

狀態：自動測試全過、兩輪交叉審查複核皆無「要修」；**等本人實際操作確認**。沒有 migration，PROTECT／RESTRICT 規則沒改；沒有操作真實資料。

## 做了什麼

- 每個結果頁（四種結果類型，含剛做完跳過去；訪客頁除外）最後一條色帶依序為連結列 → 重測提醒（僅生活影響問卷有）→ 紅色「刪除這筆紀錄」，各隔 `1rem`，連到確認頁 `/submission/<id>/delete`（`e71e2356`）。
- 確認頁：標題「確定要刪除 YYYY/MM/DD 的「主題」紀錄嗎？」（同一份問卷同一天有別筆時加時間）、灰卡（全名、日期、結果摘要）、置中的紅色「確定刪除」和藍框「取消」。字與版面照本人在 [#795 設計圖](../planning/redesign/mockup-795-delete-record.html) 選的。
- 我的紀錄加「管理」模式（[#794 管理模式設計圖](../planning/redesign/mockup-794-records-manage.html)，本人四段皆選 A）：「歷史」標題右邊藍色「管理／完成」（觸控範圍達 `--spacing-touch`、不用 JS，改帶 `?manage=1`）；管理模式下上方顯示純文字提示「按「刪除」會先問您，確定後才刪。」，每筆紀錄卡照舊連結果頁、右邊多一顆紅框白底「刪除」（字放大 200% 時換到卡片下；「看以前的 N 筆」維持摺疊且展開後留有內距與間距）；經 `?from=records` 走同一個確認頁與常模依據擋下規則，刪完與取消回該問卷管理模式，該問卷刪光則回我的紀錄預設非管理頁面（`31437a49`、`dba71c4f`、`a30e1c0e`）。
- 這筆在報告比較裡：灰卡下面淡藍提示「聽力報告裡「戴與不戴助聽器」的比較也會一起刪掉。」，刪掉時那組比較一起刪。
- 這筆是 IOI-HA 的常模依據：標題「這筆紀錄現在還不能刪除」，列出要先刪的 IOI-HA（舊到新、連到各自的結果頁），沒有按鈕；直接送出也什麼都不刪。
- 刪除在一個交易裡、先鎖住這筆，由下往上刪（比較 → 答案 → 紀錄）；資料庫最後一關擋下時顯示同一個說明，不是錯誤頁。
- 刪完回「我的紀錄」那份問卷的分頁，綠色訊息「已刪除 … 的「主題（代號）」紀錄。」；那份問卷沒紀錄了就回預設樣子。
- 隱私權說明三處改字（#796，本人 2026-12-01 定稿，2026-12-02 行使權利段補上「或在我的紀錄按「管理」」）；同意書版本仍為 9。

## 審查

- 自審（`/mattpocock-skills:code-review`）：修了三項（刪除時鎖住紀錄、補「剛做完」路徑測試、刪帳號改走網址）。
- 第一輪交叉審查（Codex、Gemini，審查 `6e904699...3cce4ae4`）：對照留言在 [#794](https://github.com/minuet878-prog/HearWell/issues/794#issuecomment-7330651427)，複核結果補留於 [#794](https://github.com/minuet878-prog/HearWell/issues/794#issuecomment-7332879188)。12 項，本人決定 3 項，其餘 10 項照修（`1e55cab1`）；兩位複核 10 項都回「已修好」。
- 第一輪本人決定不修程式的兩項：
  - 驗收 19 的「看診畫面」：**專案還沒有看診畫面這一頁**，這次無法驗證。之後做看診畫面時，把「刪掉的紀錄不出現」寫進那份規格。
  - 「資料庫最後一關」的測試保留換掉 `Submission.deletion` 的做法（網址打不到那一關），測試註解寫明原因。
- 第二輪交叉審查（Codex、Gemini，審查 2026-12-02 補充改動 `c487c11f..dba71c4f`）：對照留言在 [#794](https://github.com/minuet878-prog/HearWell/issues/794#issuecomment-7332879621)。11 項，本人決定 2 項（#3 結果頁區塊間距維持 `1rem` 並更新規格文字與 e2e 斷言；#10 管理模式提示句維持純文字 `<p>`）；其餘 10 項修正（`a30e1c0e`、`74018e0b`、`d6f0c6de`）經 Gemini 與 Codex 複核，兩位皆全數回「已修好」，無剩餘「要修」。
- 附帶發現的無關問題（未順手改動）：分數趨勢圖（`frontend/src/TrendChart.jsx`）的 tooltip 在 320px／200% 字級觸發時不會換行、橫向撐寬至約 840px，已另開 [#826](https://github.com/minuet878-prog/HearWell/issues/826) 追蹤。

## 驗收對照

勾選代表自動驗證，不代替本人操作確認。`T` = `screening/tests/test_delete_record.py`。

| # | 驗收條件 | 驗證 | 證據 |
|---|---|---|---|
| 1 | 結果頁底部有「刪除這筆紀錄」（四種結果類型、剛做完跳過去；訪客頁無刪除列） | ✅ 自動 | T:123、T:153、T:179；`screening/tests/test_result_gauge_page.py:121`；六種結果頁紅列與 `1rem` 間距 `e2e/main_flow.py:8298` |
| 2 | 確認頁：標題、日期（同天加時間）、灰卡摘要、兩顆按鈕；不加無法復原／趨勢圖提醒（本人補充）；紀錄還在 | ✅ 自動 | T:75、T:106、T:190 |
| 3 | 取消回結果頁，紀錄還在 | ✅ 自動 | T:190 |
| 4 | 一般表單 POST 刪掉紀錄和每題答案 | ✅ 自動 | T:75 |
| 5 | 回我的紀錄同份問卷分頁、綠色訊息（同天加時間） | ✅ 自動 | T:75、T:106 |
| 6 | 那份問卷最後一筆：回我的紀錄預設樣子／空狀態 | ✅ 自動 | T:75、T:98 |
| 7 | 在報告比較裡：確認頁有淡藍提示 | ✅ 自動 | T:399、T:411 |
| 8 | 刪掉時那組比較一起刪，其他比較和另一筆還在；報告與下載資料沒有那組 | ✅ 自動 | T:416 |
| 9 | 常模依據：擋下頁列出 IOI-HA、沒有刪除鈕 | ✅ 自動 | T:528、T:533；查詢次數不隨筆數增加 T:537 |
| 10 | 直接送出：什麼都沒刪、同一個說明（含資料庫最後一關） | ✅ 自動 | T:549、T:558 |
| 11 | IOI-HA 都刪了以後可以刪 | ✅ 自動 | T:579 |
| 12 | 刪 IOI-HA：刪得掉，依據和其他分組不變 | ✅ 自動 | T:590 |
| 13 | 別人的、不存在、沒提供的問卷：404，沒刪 | ✅ 自動 | T:222 |
| 14 | 沒登入：轉登入頁，沒刪 | ✅ 自動 | T:237 |
| 15 | 沒同意最新同意書：先到同意頁 | ✅ 自動 | T:249 |
| 16 | 沒帶 CSRF：403，沒刪 | ✅ 自動 | T:259 |
| 17 | admin 只能看 | ✅ 自動 | T:267 |
| 18 | API DELETE 回 405 | ✅ 自動 | T:267 |
| 19 | 我的紀錄、聽力報告、分享報告、下載資料都沒有那筆 | ✅ 自動（看診畫面除外，見上） | T:281 |
| 20 | 首頁下次篩檢日照剩下的最新一筆算 | ✅ 自動 | T:306（變到期）、T:320（核對日期） |
| 21 | 之後刪帳號照舊全刪（走刪除帳號網址） | ✅ 自動 | T:334 |
| 22 | 隱私權說明三處的字（含「或在我的紀錄按「管理」」）；同意書版本仍是 9 | ✅ 自動 | T:352、T:364；`screening/tests/test_consent.py`、`screening/tests/test_account_deletion.py:260` |
| 22 | 更新日期是上線那天 | ⏳ 合併當天改 `PRIVACY_UPDATED_ON` | — |
| 23 | 320px、200% 字級：確認頁（含淡藍提示）與擋下頁不左右捲 | ✅ 自動 | `e2e/main_flow.py:2389`、`:2397` |
| 補充 1 | 結果頁最後色帶順序（連結列 → 重測提醒 → 刪除列）與 `1rem` 間距、紅列樣式不變 | ✅ 自動 | `screening/tests/test_result_gauge_page.py:121`；T:123；`e2e/main_flow.py:8298`（含 HHIE-S、HHIA-S、THI、IOI-HA、SADL、SSQ12-TW） |
| 補充 2 | 我的紀錄「歷史」右邊藍色「管理／完成」（觸控目標 ≥ 2.75rem）、不用 JS、管理提示句、每筆紅框白底「刪除」（360px 100% 並排、桌面不撐寬、320px 200% 換行） | ✅ 自動 | T:644、T:654、T:698、T:801（N+1）；`screening/tests/test_history.py:1055`；`e2e/main_flow.py:2404` |
| 補充 3 | 「看以前的 N 筆」照樣摺著，管理模式展開有內距與列間距，裡面也能刪 | ✅ 自動 | T:654；`e2e/main_flow.py:2404` |
| 補充 4 | 從管理模式進確認頁（常模擋下規則一致），取消與刪完回該問卷管理模式，該問卷刪光回預設非管理 | ✅ 自動 | T:720、T:740、T:747、T:767、T:795；`e2e/main_flow.py:2404` |
| — | 確認頁導覽列「紀錄」亮起 | ✅ 自動 | T:215 |
| — | 實際操作（結果頁底部順序、我的紀錄管理模式、手機 200%） | ⏳ 本人 | — |

## 測試

第二輪修正後（`a30e1c0e`）：

- `python manage.py test --settings=config.test_settings --parallel`：3434 個，OK（skipped=1）
- `python manage.py test --settings=config.test_settings e2e.main_flow --parallel 4`：524 個，OK
- `ruff check .`、`ruff format --check .`：通過

後續純測試斷言收緊（`74018e0b`、`d6f0c6de`，未改動程式與樣式）：

- `python manage.py test --settings=config.test_settings screening.tests.test_delete_record e2e.main_flow.SharedLayoutTest.test_batch1_pages_fit_a_phone_at_double_text_size e2e.main_flow.WhiteCardRuleTest.test_result_advice_is_flat_and_the_cards_are_list_rows`：40 個，OK（`74018e0b`）；`SharedLayoutTest.test_batch1_pages_fit_a_phone_at_double_text_size`：OK（`d6f0c6de`）
- `ruff check .`、`ruff format --check .`：通過
