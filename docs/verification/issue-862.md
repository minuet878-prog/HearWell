# 返回時停在離開的地方，Chrome 和 Safari 都一樣（#862）

日期：2026-12-23。基準：`0982f0c5`（origin/main）；分支：`claude/going-back-keeps-place-c2712d`。母規格 #861，決策 ADR 0094。

狀態：等本人驗收。不碰計分、門檻、migration、權限，不需交叉審查。測試只用測試資料庫，沒有操作真實資料。

## 做了什麼

- 離開每一頁時記住捲到哪裡；按「‹」或瀏覽器的上一頁回來，等頁面自己的程式都跑完，最後才放回那個位置。
- 還沒載完時，使用者自己捲動或按鍵，網站就不再移動畫面。只是輕點一下不算。
- 回來時看過的進場動畫不重播，下面沒看過的照舊。
- 記錄只有一個數字，放在這個瀏覽器分頁裡；登入、登出、刪除帳號就全清。作答頁和送出表單後的結果頁不記。
- 留好了接法，讓摺疊（#863）和卡片（#865、#866）之後登記自己的狀態。
- GitHub 檢查多裝 WebKit（Safari 的核心），只有返回這一組用它跑。

不在這張票：摺疊區塊、「回到…」連結、卡片停在哪一張。這幾項現在還是舊的樣子。

## Safari 回錯位置

改之前先跑新測試：WebKit 四頁各 8 次，共 32 次裡 11 次回錯，Chromium 全對。原因見 ADR 0094。改之後兩個核心都全對。

## 驗收對照

斷言在 `e2e/main_flow.py` 的 `ReturnsToPlace`，用手機寬度，Chromium（Pixel 7）和 WebKit（iPhone 15）各跑一次。

| 規格編號 | 測試 | 結果 |
|---|---|---|
| 2 家人專區返回停在原處，「‹」和上一頁 | `test_going_back_to_the_family_zone_lands_where_it_was_left` | ✅ |
| 6 按下面的分頁從最上面開始 | `test_the_tab_bar_opens_a_page_at_its_top` | ✅ |
| 7 四頁連續 8 次都一樣 | `test_every_return_to_a_page_its_scripts_change_lands_in_the_same_place` | ✅ |
| 20 登出（兩處）、刪除帳號後全清 | `test_signing_out_or_deleting_the_account_clears_the_records`；登入、登出見 `return-place.test.js` | ✅ |
| 22 記錄裡只有位置 | `test_a_record_says_nothing_of_the_page` | ✅ |
| 23 新分頁沒有前一分頁的位置 | `test_a_new_tab_starts_at_the_top_with_no_records` | ✅ |
| 24 作答頁不記；草稿、訪客結果照舊 | `test_the_answer_page_and_a_sent_form_leave_no_record` | ✅ |
| 26 沒有 JavaScript 或不能存東西也能返回 | `test_without_javascript_or_storage_going_back_still_works` | ✅ |
| 27 直接到位、動畫不重播 | `test_a_return_is_at_once_and_plays_nothing_again` | ✅ |
| 28 自己先捲動或按鍵就停手 | `test_the_page_stays_put_once_the_person_has_moved_it`；輕點不算見 `test_a_page_drawn_late_still_returns_to_the_place` | ✅ |

另外測了：圖比較晚畫好的頁（趨勢圖、語言香蕉區、訪客結果）、網址帶 `#` 的頁、沒有新版瀏覽記錄功能的舊瀏覽器。

自動測試測不到「往返快取」（瀏覽器把整頁留在記憶體，返回時直接拿出來），Playwright 會關掉它。

## 測試

- Django 全套 3503 個通過（略過 1）；前端 907 個全過。
- 整套 e2e 600 個全過，其中返回這一組兩個核心共 26 個。
- 併入 `9b446dc9`（origin/main，#860「下一章」）後：Django 3514 個通過（略過 1），前端 907 個、返回這一組 26 個全過。
- 改壞驗證：把「輕點也算移動」改回去，兩個核心的測試都會失敗。

改了幾個既有測試的寫法：

- 4 個「瀏覽器裡沒有留下資料」的 e2e：比對時排除返回記錄，而且只排除內容純粹是一個位置數字的；其他東西多一筆照樣會失敗。
- `test_reminder_cancel.py`：「錯的代碼」和「帳號已刪」兩頁改成同一種請求方式之間互比，因為送出表單的頁多了「不記位置」的標記。
- `test_pages.py`、`test_speech_banana.py`：每頁多一小段程式、香蕉圖容器多一個標記，跟著補上。

## 自審

標準軸沒有違規，10 項建議；規格軸要修 1 項、建議 6 項、告知 1 項。

| 發現 | 級別 | 處理 |
|---|---|---|
| 還沒回到位置時，輕點一下就被當成「自己移動過」 | 要修 | 已修，改回舊寫法測試會失敗 |
| 較晚畫好的圖沒有等 | 建議 | 已修；語言香蕉區在 WebKit 真的回錯（差 366px），已補測試 |
| 自己先捲動時，看過的動畫會重播 | 建議 | 已修 |
| 頁內 `#` 跳轉前的位置沒存 | 建議 | 已修，有單元測試 |
| 登出前留在記憶體裡的頁，離開時會再寫一筆 | 建議 | 已修，有單元測試 |
| 沒測「網址帶 `#` 時以記錄為準」、訪客結果照舊 | 建議 | 已補 |
| iPhone 點狀態列回頂端、VoiceOver 捲動可能偵測不到 | 建議 | 留給 #867 的手機驗收 |
| ADR 0095 不在這張票內 | 告知 | 只有文件，跟 ADR 0094 同一個 commit |
| 兩個名稱不清楚、函式太長、測試的等待重複、沒用到的欄位 | 建議 | 已改 |
| README 只寫安裝 chromium | 建議 | README 已改；`AGENTS.md` 有同一句，等本人同意再改 |
| 「失敗就略過」的小函式是第三份 | 建議 | 不改：抽成共用檔會讓每一頁多載一個檔 |
| 測試的登入、暫停請求跟別組重複；畫面高度算法重複 | 建議（2 項） | 不改：沿用原本各組自己寫的做法 |
| 測試秒數表沒有新的兩組 | 建議 | GitHub 檢查跑過後再補 |

## 新舊截圖比對

全站 467 張都沒有不同：這次只改回到哪裡，不改畫面。8765 被本機另一個專案占用，所以暫時改走 18765 埠跑，跑完已還原。

## 用 iPhone 模擬器的 Safari 實際走一次

iPhone 18 Pro Max，沒登入，臨時網站和測試資料庫。家人專區捲到中間：

- 按「‹」到首頁，再按 Safari 的上一頁：停在原處。
- 點「陪診與待辦」，再按「‹」：停在原處。

8001 正被另一個 session 的預覽使用，所以走臨時網站。

看到一個原本就有的問題，這張票不處理：按 Safari 的上一頁回到捲過的頁時，Safari 的工具列會蓋住網站下面的分頁列。用還沒改的 `0982f0c5` 照同樣步驟走，也一樣會蓋住。
