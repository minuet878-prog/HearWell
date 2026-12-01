# 驗證紀錄：DESIGN.md 改回聽伴版、字重照實際載入的寫

日期：2026-12-01　分支：`docs/design-md-tingpal`

## 本人決定

- 喜歡現在網站的樣子（展廊色帶、主色 #0066cc）→ DESIGN.md 照現況寫，補 ADR 0090。
- 字重：CSS 的 500／600／800 改寫成實際顯示的 400／700（ADR 0080），畫面不變。

## 測試

- `npm run build --prefix frontend`：成功；`npm test --prefix frontend`：通過。
- Python 測試：3386 個全過。
- e2e：523 個，第一次有 2 個失敗（寫死 119 字重 800），改成 700 後 `WhiteCardRuleTest` 45 個全過。

## 交叉審查

不需要：沒有碰計分、門檻、migration、權限。
