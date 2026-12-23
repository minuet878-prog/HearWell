# 指引的「下一章」照自己的引導卡順序（#860）

日期：2026-12-23。基準：`0982f0c5`（origin/main）；分支：`claude/next-chapter-guide-order-f3af89`。

狀態：本人 2026-12-23 驗收通過。測試只用測試資料庫，沒有操作真實資料。

## 做了什麼

- 選配指引各章結尾的「下一章」，改照這個人自己的引導卡順序接（ADR 0095）；卡片上沒有的章不會被帶去，最後一章不出現這一列。
- 從卡片外的章點進來，就照選配路線往後接到第一個卡片上有的章。
- 還可能去辦補助的人（沒登入、登入但什麼都沒填、還沒開始辦），六章從身障鑑定一路接到二十五號表。沒登入沒有多查資料庫。沒有 migration，樣式和文字不變。

跟改版前不同的只有這些人：

| 誰 | 在哪一章 | 改版前 | 改版後 |
|---|---|---|---|
| 沒登入、登入但什麼都沒填、沒填進度而估算達到或無法判斷、還沒開始辦 | 身障鑑定 | 去找助聽器公司之前 | 九號表 |
| 同上 | 配戴助聽器之後 | 不出現 | 二十五號表 |
| 未達補助標準，或沒填進度而估算未達 | 身障鑑定 | 去找助聽器公司之前 | 不出現 |
| 同上 | 配戴助聽器之後 | 不出現 | 身障鑑定 |
| 有補助步驟、但不用做二十五號表（例如核定簡易型） | 配戴助聽器之後 | 二十五號表 | 不出現 |
| 已經在戴 | 身障鑑定、九號表、去找助聽器公司之前 | 路線上的下一章 | 配戴助聽器之後 |

最近問卷說在戴、但選了「正在申請」的人，順序跟著變成有補助步驟的那一組，也會多接到九號表和二十五號表。

## 驗收對照

斷言在 `screening/tests/test_guide_next_chapter.py`，每組都比對全部六章；另外註明的除外。

| AC | 測試 | 結果 |
|---|---|---|
| 1 沒登入（驗收時改成六章全接，見最後一段） | `test_signed_out_every_chapter_leads_on_to_the_next_one`；e2e `test_next_chapter_row_leads_on_and_fits` | ✅ |
| 2 登入但沒填（同上，改成六章全接） | `test_nothing_answered_every_chapter_leads_on_too` | ✅ |
| 2 還沒開始辦，含估算未達（同上，改成六章全接） | `test_not_started_every_chapter_leads_on_whatever_the_estimate` | ✅ |
| 3、5 估算達到、無法判斷（同上，改成六章全接）、未達 | `test_before_any_progress_only_an_estimate_short_of_the_threshold_changes_the_order` | ✅ |
| 4 未達補助標準 | `test_below_the_standard_the_certificate_chapter_comes_last` | ✅ |
| 6 申請中的四種進度 | `test_applying_or_with_a_certificate_the_subsidy_chapters_are_among_them` | ✅ |
| 7 簡易型 | `test_form_25_not_applicable_is_not_led_to` | ✅ |
| 8 在戴、要做二十五號表 | `test_wearing_with_form_25_to_do_every_chapter_leads_to_after_fitting_then_it` | ✅ |
| 9 在戴、不用做二十五號表 | `test_wearing_without_form_25_to_do_after_fitting_is_the_last` | ✅ |
| 10、12 問卷說在戴；改進度後跟著變 | `test_wearing_by_the_latest_questionnaire_until_applying_for_the_next_pair` | ✅ |
| 11 二十五號表沒有下一章 | 每張預期表都有這一列 | ✅ |
| 13 沒登入不多查資料庫 | 六章原有的 `assertNumQueries`（`test_guide.py`、`test_guide_assessment.py`、`test_guide_form_9.py`、`test_guide_types.py`、`test_guide_form_25.py`），數字都沒改 | ✅ |
| 14 樣子、文字、位置不變 | `test_signed_in_the_row_is_between_the_note_and_the_way_back`、`test_signed_out_the_row_is_before_the_way_back_and_the_sources`；e2e `test_next_chapter_row_leads_on_and_fits` | ✅ |
| 15 只讀本人的資料、不被快取 | `test_it_goes_by_the_reader_s_own_answers_and_is_never_cached` | ✅ |

## 測試

- 新測試先對改版前的程式跑過，會變的那幾組都失敗；改完全部通過。
- Django 全套 3514 個，通過 3513、略過 1；Ruff 兩項檢查通過。
- e2e 只跑「下一章」那一項，通過；沒有跑整套。前端程式沒改，沒有跑前端測試。

## 自審與交叉審查

- 自審（Standards、Spec 兩軸）：要修 0 項、建議 8 項。
- 交叉審查：Gemini 要修 0 項、建議 3 項。Codex 已停用，所以只有一個外部審查者。

| 發現 | 誰提出 | 級別 | 處理 |
|---|---|---|---|
| 四處註解還說下一章照選配路線，或說頁面不看個人資料 | 自審 | 建議（3 項） | 已改 |
| 沒測「估算無法判斷」 | 自審 | 建議 | 已補 |
| 沒測還沒同意新版隱私權說明的人 | 自審 | 建議 | 已補 |
| 「整列不出現」只查文字，沒查空的卡片 | Gemini | 建議 | 已補 |
| 「只讀本人資料」沒放別人的聽力圖和問卷 | Gemini | 建議 | 已補 |
| 只要順序，卻組出整副卡片；填過開始配戴日的人每頁多查一次 | 自審、Gemini | 建議 | 不改：順序只留一份，不會跟引導卡走散；多的是一次小查詢 |
| 卡片對章節的對照表跟卡片分開放，可能漏改 | 自審 | 建議 | 不改：六章的下一章都寫死在測試裡，漏改會失敗 |
| `stops_on_route` 只剩一處在用，可以併掉 | 自審 | 建議 | 不改：不在這張票的範圍 |

沒登入改成六章全接之後，Gemini 只複核這次補改：要修 0 項、建議 2 項（測試說明補一句、這份紀錄要更新），都已處理。改成還沒開始辦、什麼都沒填的人也六章全接之後，又複核一次：要修 0 項、建議 1 項（寫清楚截圖拍了哪 5 種人），已補。這次前兩輪沒有產出報告（審查代理執行了不允許的指令而中斷），不算數，第三輪改成只讀檔才有結果。

另外把 15 種人的六章都實際打開，列出每一章的「下一章」，都符合規則。

## 新舊截圖比對

- 全站 467 張沒有不同。這組截圖**沒有**拍選配指引的章節頁，只能證明其他頁沒被動到。
- 章節頁另外拍：5 種人（沒登入、未達補助標準、收到核定公文、核定簡易型、已經在戴）× 6 章 × 手機和桌機，共 60 張，用最終版重拍過。登入但沒填、還沒開始辦的人沒有拍，他們的「下一章」跟沒登入一樣，由測試逐章比對。不同的 16 張正好是上面表格列的章，只有「下一章」換了或不出現，其他都一樣。
- 8765 埠被本機另一個程式占用，所以在臨時資料夾改走 18765 埠跑，程式和截圖步驟相同。

## 驗收時本人補充（2026-12-23）

原規格照引導卡接，這幾種人會跳過九號表和二十五號表。本人驗收時分兩次改成六章全接：

1. 沒登入的人：要能把六章完整走過。
2. 還沒開始辦的人（之後會辦），和登入但什麼都沒填的人（跟沒登入一樣）。沒填進度、但估算達到門檻或無法判斷的人，也算在這一組。

程式、測試和 ADR 0095 都已改。引導卡本身沒有改；沒填進度而估算未達的人，仍跟未達補助標準的人一樣，身障鑑定排最後。
