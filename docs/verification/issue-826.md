# 趨勢圖說明框（Tooltip）在 320px／200% 字級水平溢出（#826）

日期：2026-12-02。分支：`fix/826-trend-tooltip-overflow`。Issue：[#826](https://github.com/minuet878-prog/HearWell/issues/826)。

狀態：自動測試與自審通過、**本人實際操作確認通過（2026-12-02）**。只改前端趨勢圖說明框樣式，未碰到計分、分級、門檻、migration 或權限，**不需交叉審查**。

## 做了什麼

- 根因：Recharts 3.10.1 的 `DefaultTooltipContent` 預設 `whiteSpace: "nowrap"`，且 Recharts 定位說明框時會把水平位移 `translateX` 下限卡在繪圖區左緣 `viewBox.x`（`margin.left = side`，100% 字級為 16px、200% 字級為 32px）。
- 修正（本人選定方案 A）：在 `frontend/src/TrendChart.jsx` 的 `<Tooltip>` 加上：
  - `wrapperStyle={{ maxWidth: `calc(100% - ${side}px)` }}`，使說明框即使被卡在 `side` 也不會超出圖表與 320px 畫面；
  - `contentStyle` 補上 `whiteSpace: "normal"` 與 `overflowWrap: "break-word"`，允許長內容自動折行；不動 `site.css`，不增加 CSS 體積預算；桌機寬螢幕上仍自動貼合內容維持單行。
- 測試：
  - `frontend/src/TrendChart.test.jsx`：驗證 18px（100%）與 36px（200%）根字級下，說明框外層 `maxWidth` 分別為 `calc(100% - 16px)` 與 `calc(100% - 32px)`，內層為 `whiteSpace: "normal"`、`overflowWrap: "break-word"`。
  - `e2e/main_flow.py`（`RecordsT465Test.test_trend_chart_tooltip_fits_a_phone_at_double_text_size`）：驗證 320px 手機、200% 字級（涵蓋載入後放大與載入前已為 200% 兩種情境）觸發趨勢圖說明框後，說明框可見、整頁無橫向捲動且無元素被截斷，且說明框右緣留在圖表容器內。修正前同測試重現溢出（`scrollWidth` 841px／857px > 320px）。

## 審查

- 自審（對照 `CODING_STANDARDS.md` 與 diff）：0 項要修。全站排查僅 `TrendChart.jsx` 使用 Recharts `<Tooltip>`，無其他同源位置。
- 交叉審查：不需交叉審查（未涉及計分、分級、門檻、動資料 migration 或權限）。

## 驗收對照

勾選代表自動驗證，不代替本人操作確認。

| # | 驗收項目 | 驗證 | 證據 |
|---|---|---|---|
| 1 | 320px／200% 字級觸發趨勢圖說明框時會自動換行、整頁無橫向捲動（`scrollWidth <= 320`）且不被截斷 | ✅ 自動 | `e2e/main_flow.py:15205-15247`（含載入後放大與載入即 200% 兩種情境） |
| 2 | 說明框右緣留在圖表容器內（不因 `translateX = side` 往右突出） | ✅ 自動 | `frontend/src/TrendChart.test.jsx:234-267`、`e2e/main_flow.py:15237-15247` |
| 3 | CSS 體積預算與現有前端／標準檢查未破壞 | ✅ 自動 | `npm test --prefix frontend`（含 `bundle.test.js`）、`screening.tests.test_standards` |
| 4 | 實際操作確認（320px／200% 手機與桌機檢視趨勢圖說明框） | ✅ 本人（2026-12-02） | 驗收通過 |

## 測試

- `npm run build --prefix frontend`：通過
- `npm test --prefix frontend`：52 個檔案、881 個測試全通過
- `python manage.py test --settings=config.test_settings e2e.main_flow.RecordsT465Test`：5 個測試全通過
- `python manage.py test --settings=config.test_settings screening.tests.test_standards`：27 個測試全通過
- `ruff check .`、`ruff format --check .`：通過
