# 重繪助聽器相關插圖（溫暖醫療衛教風）

日期：2026-12-04。基準：`f8bfa8f7`（`main`）；分支：`redraw_hearing_aid_graphics`。

狀態：2026-12-04 本人檢視全覽圖並回覆「沒問題」，驗收通過。自動測試（單元、前端建置與 bundle 預算、Playwright E2E、Ruff）全過。本次僅重繪靜態圖片、SVG 模板與對應樣式／測試，不碰計分、門檻、資料 migration 或權限，依 `AGENTS.md` 不需交叉審查。

## 改了什麼

- **18 張靜態 AI 衛教插畫**（壓縮最佳化為 14–69 KB JPEG，存於 `screening/static/screening/hearing_aids/`，含 `loading="lazy"` 與 `alt="" aria-hidden="true"`）：
  - `/guide/types-and-prices`：3 張外型圖（`type_bte` 搭客製耳模、`type_ric` 縮小機體凸顯迷你比例、`type_ite` 依實物照繪製），並將 `.aid-type-art` 改為 flex 置中裁切以防原圖撐出外框。
  - `/family/hearing-aids#care-title`：9 張日常保養圖（掛在耳後 5 張、戴在耳內 4 張，全數統一新版耳內型外殼）。
  - `/family/hearing-aids#wear-title`：6 張靜態配戴步驟圖（`wear_left_right`、`behind_ear_switch_on`、`behind_ear_put_away`、`in_ear_switch_on`、`in_ear_line_up`、`in_ear_put_away`）。
- **12 張「▶ 看動作」互動動畫精修暖色賽璐璐 SVG**：
  - 保留原有 `data-motion` JSON 與各層零件索引不變，重繪暖色耳廓立體陰影、香檳米機身光澤、霧白耳模／耳塞、貼合實物照的耳內型外殼、自然手指與藍箭頭／紅叉。
  - 顏色與描邊直接內嵌為 SVG 呈現屬性，並清掉不再使用的舊 `.care-drawing`／`.aid-type-art svg` 樣式，使 `site.css` brotli 體積維持在原本預算內。

## 驗收對照

| 項目 | 驗證 | 證據 |
|---|---|---|
| 日常保養 9 張新圖顯示且無障礙隱藏 | ✅ 自動 | `screening/tests/test_family_care.py`、`e2e.main_flow.FamilyCareTest` |
| 怎麼戴上、拿下 18 張新圖（含 12 張動畫） | ✅ 自動 | `screening/tests/test_family_wear.py`、`screening/tests/test_wear_motion.py`、`e2e.main_flow.FamilyWearTest`、`e2e.main_flow.WearMotionTest` |
| 選配指引 3 張外型新圖與無品牌名稱 | ✅ 自動 | `screening/tests/test_guide_types.py` |
| `site.css` 體積與前端規範（無 `px` 字級、無未授權小字） | ✅ 自動 | `frontend/src/bundle.test.js`、`screening/tests/test_standards.py` |
| 全部 30 張視覺風格與細節 | ✅ 本人驗收（2026-12-04） | 審圖總覽核對後回覆「沒問題」 |

## 測試結果

- 前端建置：`npm run build --prefix frontend` 通過。
- 前端單元測試：`npm test --prefix frontend -- src/bundle.test.js src/wear-motion.test.js`（21 項全過）。
- Django 單元測試：`manage.py test --settings=config.test_settings --parallel`（3,387 項全過，1 skipped）。
- Playwright 端對端測試：`manage.py test --settings=config.test_settings e2e.main_flow.FamilyCareTest e2e.main_flow.FamilyWearTest e2e.main_flow.WearMotionTest`（15 項全過）。
- Ruff：`ruff check .` 與 `ruff format --check` 全過。
