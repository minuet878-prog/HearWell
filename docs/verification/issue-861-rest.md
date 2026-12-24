# 返回時回到離開的地方，剩下的四張票（#863–#866）

日期：2026-12-24。基準：`51696915`（origin/main）；分支：`feat/return-to-place-rest`。母規格 #861，決策 ADR 0094（含本次補充）。

狀態：本人 2026-12-24 驗收通過（#867 實體 iPhone 與 Android 驗收於部署後走一次）。不碰計分、門檻、migration、權限，不需交叉審查（登入／登出清除返回記錄已在 #862 上線，這次未動）。測試只用測試資料庫，沒有操作真實資料。

## 做了什麼

- **#863 摺疊區塊**：新增 `frontend/src/return-folds.js`（由 `site-shell-main.js` 啟動），以 `id` 或頁面內順序編號記錄 `<details>` 開合狀態（不記標題文字）；涵蓋一般摺疊、開頁主動收起的摺疊、結果頁一次只開一個的摺疊、以及 React 晚畫出來的摺疊（聽力圖輸入加 `id="audiogram-values"`、`id="audiogram-howto"`，語言香蕉區用 `MutationObserver` 補還原）。訪客結果頁 `guest-results.js` 改為只在點擊 `summary` 時搶焦點，且在往返快取重讀後保留既有摺疊狀態。
- **#864「回到…」與「回…」連結**：全站模板 37 處加上 `data-return-link`（404 的 `回上一頁` 沿用 `data-back-link`，合計 38 處），由 `screening/tests/test_return_links.py` 自動守住不遺漏。新增 `frontend/src/return-link.js`，以 Navigation API 往前找同分頁最近一筆同路徑（忽略 `?` 查詢參數）且有返回記錄的歷史項目，一次跳回並維持「載入中…」與防連點；舊瀏覽器退回只在上一頁剛好是目的地時返回，其餘照一般連結打開。
- **#865 左右滑卡片與點選看說明**：`card-stack.js` 記第幾張、`pick-explain.js`（改為 Vite entry，共用 `keepState`）記每題第幾個選項（步驟勾選不記）；透過 `quietly.js` 暫停 `aria-live` 避免返回時重複朗讀，並結束卡片轉場動畫。
- **#866 引導卡與照顧旅程＋Safari `#` 晚捲修正**：`guide.js` 用卡片代號（`data-card`）記錄引導卡，那張不在了就停在目前這一步；`step-list.js` 記首頁照顧旅程第幾步，載入前使用者自己點開別步就不覆蓋。修正 WebKit 返回帶 `#` 網址（如 `/guide#contents-title`）在 `DOMContentLoaded` 甚至 `load`＋字型載入完後約 50ms 仍會捲回錨點的問題：在 `return-place.js` 還原期間與載入完成後 200ms 監聽 `scroll` 立刻放回原位，並在 `layout.html` 把滑鼠按壓／拖曳捲軸也計入 `window.personMoved`。原因已補記於 ADR 0094。

## 驗收對照（規格 #861）

除另有註明外，端對端測試均以手機寬度在 Chromium（Pixel 7）與 WebKit（iPhone 15）各跑一次，位於 `e2e/main_flow.py`。

| 規格編號 | 測試與位置 | 結果 |
|---|---|---|
| 1 家人專區「回到家人專區」回原位 | `ReturnsByLink.test_back_to_the_family_zone_lands_where_it_was_left`（`e2e/main_flow.py:21691`） | ✅ |
| 2 家人專區「‹」與上一頁回原位 | `ReturnsToPlace.test_going_back_to_the_family_zone_lands_where_it_was_left`（`e2e/main_flow.py:20634`） | ✅ |
| 3 連看三章後「回到助聽器選配與補助」一次跳回，再按「‹」回指引前頁 | `ReturnsByLink.test_back_to_the_guide_skips_the_chapters_read_since`（`e2e/main_flow.py:21700`） | ✅ |
| 4 同分頁看多次回最近一次 | `ReturnsByLink.test_a_page_seen_more_than_once_returns_to_the_last_place`（`e2e/main_flow.py:21714`） | ✅ |
| 5 沒看過那一頁照舊在最上面 | `ReturnsByLink.test_a_page_not_seen_yet_opens_at_its_top`（`e2e/main_flow.py:21726`） | ✅ |
| 6 下方分頁回去在最上面 | `ReturnsToPlace.test_the_tab_bar_opens_a_page_at_its_top`（`e2e/main_flow.py:20660`） | ✅ |
| 7 四頁連返 8 次位置一致 | `ReturnsToPlace.test_every_return_to_a_page_its_scripts_change_lands_in_the_same_place`（`e2e/main_flow.py:20623`） | ✅ |
| 8 「回我的紀錄」回同問卷同位置 | `ReturnsByLink.test_back_to_my_records_keeps_the_questionnaire_and_the_place`（`e2e/main_flow.py:21737`） | ✅ |
| 9 四種摺疊（一般、開頁收起、單開、React 晚畫） | `ReturnsToFolds` 四組測試（`e2e/main_flow.py:21025-21109`） | ✅ |
| 10 預設打開的摺疊收起後仍收著 | `ReturnsToFolds.test_a_fold_open_at_first_is_still_shut_and_one_at_a_time_holds`（`e2e/main_flow.py:21039`） | ✅ |
| 11 引導卡點進章節回來停原卡並見「已完成」 | `ReturnsToSteps.test_the_guide_comes_back_to_the_card_left_with_its_stamp`（`e2e/main_flow.py:21488`） | ✅ |
| 12 從首頁／分頁重開指引停在目前這一步 | 同上（`e2e/main_flow.py:21513-21523`） | ✅ |
| 13 照顧旅程回原步、按首頁回目前步 | `ReturnsToSteps.test_the_care_journey_comes_back_to_the_step_left`（`e2e/main_flow.py:21568`） | ✅ |
| 14 引導卡消失時停目前步、不出錯 | `ReturnsToSteps.test_a_card_that_is_gone_leaves_the_guide_at_the_step_to_do_now`（`e2e/main_flow.py:21525`） | ✅ |
| 15 「了解」「問卷」滑到第 3 張，回來仍第 3 張、重開第 1 張 | `ReturnsToCards.test_the_stacked_cards_come_back_to_the_one_left`（`e2e/main_flow.py:21270`） | ✅ |
| 16 家人專區三頁說明還在、步驟勾選全空 | `ReturnsToCards.test_the_picked_explanation_is_still_there_and_no_tick_is`（`e2e/main_flow.py:21338`） | ✅ |
| 17 全站 38 處連結標記與代表頁 e2e | `screening/tests/test_return_links.py:55-119`、`ReturnsByLink.test_every_way_back_*`（`e2e/main_flow.py:21764-21838`） | ✅ |
| 18 Ctrl/⌘／另開分頁照舊開新分頁 | `ReturnsByLink.test_a_new_tab_is_still_a_new_tab`（`e2e/main_flow.py:21841`） | ✅ |
| 19 試算結果→意見回饋→「回到剛才那一頁」不重送表單 | `ReturnsByLink.test_no_form_is_sent_again`（`e2e/main_flow.py:21860`） | ✅ |
| 20 登出（兩處）／刪除帳號全清 | `ReturnsToPlace.test_signing_out_or_deleting_the_account_clears_the_records`（`e2e/main_flow.py:20957`） | ✅ |
| 21 登入前後不回舊畫面 | `ReturnsByLink.test_signing_in_or_out_leaves_no_way_back_to_the_page_before_it`（`e2e/main_flow.py:21899`） | ✅ |
| 22 記錄僅含位置、數字與 ASCII 代碼 | `ReturnsToPlace.test_a_record_says_nothing_of_the_page`（`e2e/main_flow.py:20926`） | ✅ |
| 23 新分頁無前一分頁記錄 | `ReturnsToPlace.test_a_new_tab_starts_at_the_top_with_no_records`（`e2e/main_flow.py:20745`） | ✅ |
| 24 作答頁不記、草稿與訪客結果照舊 | `ReturnsToPlace.test_the_answer_page_and_a_sent_form_leave_no_record`（`e2e/main_flow.py:20887`） | ✅ |
| 25 舊瀏覽器退回只在上一頁是目的地時返回 | `ReturnsByLink.test_an_older_browser_returns_from_the_next_page_only`（`e2e/main_flow.py:21927`） | ✅ |
| 26 關 JS 或停用儲存照舊運作無錯誤 | `ReturnsToPlace`（`:20758`）、`ReturnsByLink`（`:21960`） | ✅ |
| 27 直接到位無捲動動畫、看過的動畫不重播 | `ReturnsToPlace`（`:20848`）、`ReturnsToCards`（`:21306`）、`ReturnsToSteps`（`:21434`） | ✅ |
| 28 載入中自己先捲／按鍵／按壓捲軸則停手 | `ReturnsToPlace.test_the_page_stays_put_once_the_person_has_moved_it`（`:20799`）、`return-place.test.js` | ✅ |
| 29 連結外觀不變、全站截圖比對無差異 | `scripts/visual_diff.py` 466 張全數相同 | ✅ |
| 30 iPhone Safari 與 Android 實機走 1、3、9、11 | iPhone 18 Pro Max 模擬器已走過（見下方）；實體 iPhone 與 Android 待本人驗收 | ⏳ |

## 測試結果

併入最新 `origin/main`（`51696915`）並重建前端後執行：

- 前端單元測試：`npm test --prefix frontend` → 55 檔、936 項全過（含 `bundle.test.js` CSS 大小上限檢查通過）。
- Django 測試：`manage.py test --settings=config.test_settings --parallel` → 3517 項通過（略過 1）。
- 格式檢查：`ruff check .`、`ruff format --check .` 全過。
- 端對端測試：`manage.py test --settings=config.test_settings e2e.main_flow --parallel 4` → 665 項中 662 項通過；唯一失敗的 3 個子測試為既有 `PickExplainBackTest`（舊預期返回時單選不保留，與規格 #861 第 16 條衝突）。依規格測試決定更新為「返回保留選項與說明、重新整理仍全空」後單獨重跑通過。
- WebKit 穩定度驗證：修好 `return-place.js` 後，`ReturnStepsSafariTest.test_received_goes_on_as_before_and_a_return_does_not_play_it_again` 連跑 20 次全過，延遲圖片探測連跑 20 次 0 次偏移（實測抓到 WebKit 在 `DOMContentLoaded` 後兩次試圖跳往 `#contents-title` 並於同毫秒放回原位）。

## 自審

基準 `origin/main`，檢查全部 75 個改動檔案與規格 #861 全部 30 條驗收條件：

- 規範軸：0 項違規。不碰計分、門檻、migration、權限，確認不需交叉審查。
- 程式與規格軸：

| 發現 | 級別 | 處理 |
|---|---|---|
| `pick-explain.js` 在腳本載入前若使用者已先點選單選鈕，`keepState("picks").put` 會用舊記錄覆蓋使用者剛選的選項 | 要修 | 已修（`86525360`），補 TDD 單元測試 |
| 舊 `PickExplainBackTest` 與規格第 16 條衝突 | 要修 | 已更新預期並補測重新整理仍清空（`79981957`） |
| 舊瀏覽器退回用的 `hearwell:last-place` 在登出時未刪（只存隨機鍵名，且對應記錄已全清，不會回錯） | 告知 | 維持現狀，無隱私或功能影響 |

## 全站視覺比對

執行 `py313/bin/python scripts/visual_diff.py` 比對 `51696915`（main）與 `feat/return-to-place-rest`：

- 共 **466 張**截圖，**466 張完全相同，0 張有差異**，0 頁字型或基礎字級不同。
- 對照頁：`e2e-artifacts/visual-diff/branch-diff/gallery.html`。

## iPhone 模擬器 Safari 實測（#867 代理部分）

環境：iPhone 18 Pro Max 模擬器（iOS 27.0），臨時測試資料庫伺服器（`http://127.0.0.1:18001`，未動真實資料）。

- **家人專區往下捲 → 點「陪診與待辦」→ 按「‹」**（同時驗證 PR #872）：停在原捲動位置，未跳回頂端。
- **家人專區往下捲 → 點「怎麼跟他說話」→ 按「回到家人專區」**（規格 1）：停在原捲動位置。
- **加到主畫面（`/add_to_home`）展開第 2 個摺疊「我用 Android」→ 離開 → 按 Safari 上一頁**（規格 9、往返快取）：位置相同，第 2 個摺疊仍維持展開。
- **登入後 `/guide` 往下捲 →「身障鑑定」→「下一章」（九號表）→「回到助聽器選配與補助」**（規格 3）：跨過中間章節一次跳回 `/guide` 原捲動位置，Safari 上一頁回到原本狀態。
- **登入後首頁照顧旅程切到第 4 步 → 點進連結 → 按「‹」**（規格 13）：回到首頁原捲動位置，第 4 步仍打開。
- **本機 HTTP 與正式 HTTPS 的往返快取差異**：在 `http://127.0.0.1` 下，Safari 依 WebKit 規則只對 HTTPS 的 `Cache-Control: no-store` 停用往返快取，因此在純 HTTP 本機點進「去找助聽器公司之前」再返回 `/guide` 時，Safari 直接拿出記憶體快取（仍顯示做完 3 項），按重新整理後才顯示第 7 張與做完 4 項；正式站 `https://tingpal.tw` 為 HTTPS（先前已在 `https://tingpal.tw/family/hearing-aids` 確認 `no-store` 返回會重新向伺服器抓頁），規格 11 建議部署後在正式站實體 iPhone 確認一次。

## 驗收時請本人確認

1. 聽力圖輸入頁返回後從第 1 步開始（當成規格排除的「表單填到一半」），進到第 2、3 步時「用數值輸入」「怎麼標記」會還原上次開合。
2. 問卷左右滑卡片是記第幾張，推薦順序若變動可能停在另一份問卷；回到第 3 張後往回滑，第 1、2 張的進場圖會再播一次；返回後 1 秒內就換卡片或選項，報讀軟體可能不會唸那一次（建議皆維持現狀，#867 實機確認）。
3. 實體手機 #867 走一次規格 1、3、9、11（含登入後頁面、家人專區連按兩下「回到家人專區」、訪客結果頁展開摺疊後離開再返回、以及 PR #872 的家人專區→陪診與待辦→返回）。
