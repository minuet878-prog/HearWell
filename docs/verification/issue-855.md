# 助聽器效益重測的 email 提醒（#855）

日期：2026-12-23。基準：`67bd0f7c`（origin/main）；分支：`feat/benefit-reminder`。

狀態：等本人驗收。測試只用測試資料庫和假信箱，沒有寄出真的信，沒有操作真實資料。

## 做了什麼

- 首頁照顧旅程第 6 步多了按鈕「到期時寄 email 提醒我」；開始戴助聽器滿 3 個月那天寄一封信，請本人做第二次效益問卷（IOI-HA）。
- 帳號設定的「email 提醒」改成兩列開關：聽覺困擾重測、助聽器效益重測。各開各的，取消互不影響。
- 跟原本的提醒共用每天 09:00 的排程和每日寄信上限；VPS 的排程不用改。
- 新增兩張資料表（migration 0049），不動既有資料。

## 驗收對照

斷言在 `screening/tests/test_benefit_reminder.py`。

| AC | 測試 | 結果 |
|---|---|---|
| 1 第 6 步按下就開啟，第 7 步不變 | `test_one_press_turns_it_on_and_leaves_step_7_s_off`、`test_one_press_leaves_step_7_s_on`；e2e `BenefitReminderTest` | ✅ |
| 2 滿 3 個月那天寄一封，不重寄 | `test_once_on_the_day_3_months_are_worn` | ✅ |
| 3 改日期照新的寄 | `test_a_changed_fitting_date_moves_the_day` | ✅ |
| 4 做完第二次就不寄 | `test_not_once_the_second_one_is_done` | ✅ |
| 5 只開一種只收到那一種 | `test_each_reminder_sends_only_its_own` | ✅ |
| 6 「取消提醒」只關這一種 | `test_opening_it_cancels_nothing_and_its_button_only_this_one`、`test_one_reminder_s_code_does_not_cancel_the_other` | ✅ |
| 7 沒有 email 或沒確認就不能開 | `test_without_an_email_or_unconfirmed_it_leads_to_the_account_settings` | ✅ |
| 8 刪帳號一起刪 | `test_deleting_the_account_deletes_the_setting_and_what_was_sent` | ✅ |

## 測試

- 併入 `cf4ae49b`（origin/main）後：Django 全套 3496 個，通過 3495、略過 1。前端全套通過，CSS 沒超過上限。
- 併入後整套 e2e 570 個通過；之後只改了「設定 email」頁（見下一段），重跑 Django 全套。

## 交叉審查

- 本人 2026-12-23 決定只用 Antigravity（Gemini），Codex 已停用。所以這次只有一個外部審查者。
- 第一輪：要修 2 項、建議 7 項。複核：2 項要修都已解決，沒有新的要修。

| 發現 | 級別 | 處理 |
|---|---|---|
| 開關滑過、按下沒有變色 | 要修 | 已修，沿用勾選框的變暗 90%，e2e 有測 |
| 兩個新的後台列表沒有查詢次數測試 | 要修 | 已補 |
| 測試沒查隱私權更新日期 | 建議 | 已補 |
| 測試沒查「第 7 步原本已開啟」和狀態文字 | 建議 | 已補 |
| 開關的滑過樣式放錯層（複核時提出） | 建議 | 已移 |
| 下載我的資料拿掉空日期的判斷 | 建議 | 不改：開啟時一定寫日期，複核同意 |
| 開關借用聽力圖遮蔽開關的樣式名稱 | 建議 | 不改：另寫一份會超過 CSS 上限，改名要動到聽力圖 |
| 信件 html、txt 文案各寫一次；兩處各有 `Kind` | 建議（2 項） | 不改：沿用原本重測提醒的寫法 |
| 隱私權說明沒寫首頁也能打開聽覺困擾重測提醒 | 建議 | 本人決定補上「首頁」，測試有查 |

## 看截圖時自己找到的

- 按下提醒後回到首頁，第 6 步的標題被頁首蓋住，桌機的提示框也被裁掉。已修，Gemini 複核沒有要修；它建議 e2e 改量標題那格的頂端，已改。

## 新舊截圖比對

458 張裡 11 張不同：帳號設定、隱私權說明（各種寬度）、後台首頁和問卷列表（多了兩個新資料表的選單）。帳號設定頁的頁尾有 2 張被標出來：內容和排版一樣，只是整頁變高，字的邊緣差不到一個像素。首頁第 6 步的按鈕不在比對範圍（測試帳號沒有開始配戴日），另外截圖看過。

8765 被本機另一個專案占用，所以用暫存副本改走 18765 埠跑，程式和截圖步驟相同。

## 驗收時本人標註（2026-12-23）

「補上 email」頁：標題改「設定 email」並跟小鳥對齊，刪掉引言和說明兩句，按鈕「儲存」改「寄確認信」。分頁標題和意見回饋記錄的頁名跟著改。

確認信箱的信：刪掉「確認以後，忘記密碼時才能把重設密碼信寄給您，也能收重測提醒。」，HTML 和純文字版都改。
