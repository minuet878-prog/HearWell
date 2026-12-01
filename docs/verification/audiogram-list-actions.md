# 聽力圖頁按鈕改卡片＋「我的紀錄」空白狀態間距（小改動，無 issue）

日期：2026-12-01。基準：`933569e1`（origin/main）；分支：`feat/records-actions-tidy`。

狀態：2026-12-01 本人回覆「ok」。自動測試全過。只改畫面；沒改計分、分級、門檻，沒有 migration，也沒碰權限，所以不需要交叉審查。沒有操作真實資料。

## 怎麼選的

- 聽力圖頁：本人覺得「按鈕太多」。看了比較頁 [mockup-audiogram-actions.html](../planning/redesign/mockup-audiogram-actions.html) 的 A–D 四種做法，選 **B：一顆主按鈕＋圖示卡片**。實作時三張卡片沒有像設計圖那樣包在同一個白框裡，而是分開放，沿用聽力圖詳細頁那種卡片。
- 「我的紀錄→問卷」沒紀錄時：標題和「去做問卷」黏在一起，按鈕也撐滿整個寬度。本人選「只補間距＋限寬」，不加說明文字。

## 原因（空白狀態）

共用的空白狀態元件（`empty_state.html`）靠說明文字的下邊距把按鈕推開。這頁沒有說明文字，間距就是 0。按鈕也沒放進聽力圖頁用的窄欄，所以撐滿整塊的寬度。另外三頁（聽力圖、報告、分享）都有說明文字，不受影響。

## 行為

- 聽力圖頁：只有「記錄聽力圖」是藍色實心按鈕。下面依序是「從 iPhone 匯入」（健康 App 裡的聽力檢查）、「看語言香蕉區」（看哪些說話聲可能不容易聽到，最新一張有氣導資料才出現）、「比較聽力圖」（看聽力有沒有變化）。
- 只有一張聽力圖時，「比較聽力圖」是變淡、按不下去的卡片，沒有箭頭，小字寫「要有兩張聽力圖才能比較」。
- 「我的紀錄」空白狀態：標題和按鈕之間空 1rem；按鈕寬度跟聽力圖頁的「記錄聽力圖」一樣。

## 驗收對照

勾選代表自動驗證，不代替本人操作確認。

| 需求 | 驗證 | 證據 |
|---|---|---|
| 「記錄聽力圖」是唯一的實心按鈕 | ✅ 自動（既有） | `screening/tests/test_records_redesign.py:175` |
| 匯入、香蕉區、比較是「記錄聽力圖」下方依序排列的卡片 | ✅ 自動（新增） | `screening/tests/test_records_redesign.py:206` |
| 香蕉區卡片連到最新一張，有說明小字 | ✅ 自動 | `screening/tests/test_records_redesign.py:197` |
| 匯入卡片在「記錄聽力圖」之後 | ✅ 自動 | `screening/tests/test_audiogram_import.py:247`；e2e 點卡片進匯入頁 `e2e/main_flow.py` `AppleHearingTestImportTest` |
| 少於兩張時比較是變淡、不是連結的卡片，有原因；兩張以上變連結 | ✅ 自動 | `screening/tests/test_audiogram.py:1229` |
| 空白狀態：按鈕和標題至少隔 16px，寬度跟聽力圖頁的按鈕一樣 | ✅ 自動（新增；換回舊程式會失敗，量到 0） | `e2e/main_flow.py:17706` |
| 聽力圖卡片的縮圖、程度標籤照舊 | ✅ 自動（測試只改成找聽力圖卡片） | `screening/tests/test_layout.py`、`screening/tests/test_audiogram_thumbnail.py`、`e2e/main_flow.py:4714` |
| 實際看起來 | ✅ 本人 | 2026-12-01 回覆「ok」 |

## 測試

- `python manage.py test --settings=config.test_settings --parallel`：3396 個，OK（skipped=1）。
- `python manage.py test --settings=config.test_settings e2e.main_flow --parallel 4`：524 個，OK。
- `ruff check .`、`ruff format --check .`：通過。
