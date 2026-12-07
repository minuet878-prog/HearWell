# 灰色收尾接頁尾、結果頁標題置中、「還可以做的事」一欄（小改動，無 issue）

日期：2026-12-07。基準：`bbd38468`（origin/main）；分支：`fix/footer-gray-end`。

狀態：2026-12-07 本人在本機看過，回覆「ok 沒問題了」。自動測試全過。只改樣式與模板的 class，沒碰計分、分級、門檻、migration、權限，所以不需要交叉審查。沒有操作真實資料；截圖用 `e2e/screenshots.py`，在臨時測試資料庫上拍。

## 怎麼選的

- 頁尾：本人覺得首頁「加到手機主畫面」灰帶和灰色頁尾中間的白色空隙很怪。比較頁 `docs/planning/redesign/mockup-footer-gap.html`（A 最後一段改白、B 灰帶接頁尾＋小鳥圓章），本人選 **B**，範圍只限最後一段是灰色的頁面；白色收尾的頁面維持拱門。
- 結果頁標題：本人要求「想知道更多」「還可以做的事」置中。
- 還可以做的事：電腦上三種寬度混在一起。比較頁 `docs/planning/redesign/mockup-result-actions.html`（A 三欄對齊，即 12/2 未合併的 `fix/result-actions-grid`；B 置中一欄），本人選 **B**。

## 行為

- 最後一段是灰色的頁面（首頁的未登入版與還沒做過問卷版、了解、聽損模擬、聽力圖詳細頁、言語香蕉圖、問答小助手）：灰帶直接接頁尾，交界一條細線（`--color-border`），小鳥放在線上的白色圓章裡。
- 其他頁面頁尾不變（白色空隙＋灰色拱門）。
- HHIE-S／HHIA-S、SSQ12-TW、SADL 結果頁兩個段落標題置中。
- 四種結果頁（含 IOI-HA）的「還可以做的事」在電腦上收成內容寬度（40rem）置中一欄，順序和手機一樣。手機版不變。
- 前端 CSS 預算（brotli）多 70 bytes：29,221 → 29,291（`frontend/src/bundle.test.js`）。

## 驗收對照

| 需求 | 驗證 | 證據 |
|---|---|---|
| 灰色收尾的頁面：頁尾貼著灰帶、有細線、圓章 | ✅ 自動（新增，舊程式上會失敗） | `e2e/main_flow.py` `test_a_grey_last_band_meets_the_footer_at_a_line`（grey=True） |
| 白色收尾的頁面維持白色空隙與拱門 | ✅ 自動（新增） | 同上（grey=False，做過問卷的首頁） |
| 結果頁段落標題置中 | ✅ 自動（新增，舊程式上會失敗） | `e2e/main_flow.py` `test_result_actions_are_one_centred_column_on_a_desktop` |
| 「還可以做的事」電腦上同寬、同一欄、置中 | ✅ 自動（新增） | 同上 |
| 實際看起來 | ✅ 本人 | 2026-12-07 本機確認 |

## 測試

- `python manage.py test --settings=config.test_settings --parallel`：通過
- `npm test --prefix frontend`：875 項通過
- `python manage.py test --settings=config.test_settings e2e.main_flow --parallel 4`：564 項通過（新增兩項前）；新增兩項另外單獨跑通過
- `ruff check .`、`ruff format --check .`：通過
