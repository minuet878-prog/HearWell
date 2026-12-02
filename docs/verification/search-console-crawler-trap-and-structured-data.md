# 搜尋引擎爬蟲陷阱修正、補助試算標題定稿與 JSON-LD 結構化資料

2026/11/30。依 Google Search Console 索引明細與成效報表（254 筆「遭到 noindex 標記排除」、206 次曝光中「助聽器補助」相關查詢最高）進行的搜尋優化，不更動畫面、計分、門檻、資料庫結構或權限。

## 變更內容

1. **修正意見回饋頁尾爬蟲陷阱**
   - `screening/context_processors.py` 將 `feedback`、`feedback_sent` 加入 `NO_WAY_BACK`，使意見回饋頁本身的頁尾連結只帶 `page=`，不再將目前的 `/feedback?...` 重複包進 `next=`。
   - `screening/views/feedback.py` 對 `feedback` 與 `feedback_sent` 回應加上 `X-Robots-Tag: noindex, nofollow`。
   - `screening/templates/screening/layout.html` 頁尾意見回饋連結，以及帶 `?next=` 或第三方登入轉址的 `guide/index.html`、`login.html`、`register.html`、`line_button.html`、`google_button.html` 加上 `rel="nofollow"`。
2. **定稿 `/guide/subsidy` 搜尋標題與描述**
   - 依負責人選定方案 B，將標題定稿為「助聽器補助申請與試算：最多可以拿多少？｜聽伴」，描述維持原稿，補入 `docs/planning/found-by-family/search-basics-titles.md`（列 C8，狀態「可」），納入 `test_search_titles.py` 與 `test_subsidy_estimate.py` 自動核對。
3. **全公開頁面加上 JSON-LD 結構化資料**
   - `screening/public_pages.py`、`screening/context_processors.py`、`screening/templates/screening/layout.html` 為全站 34 個公開頁面的 `<head>` 輸出 `<script type="application/ld+json">`：首頁為 `Organization`＋`WebSite`（站名「聽伴」、備用名 `tingpal`）＋`WebPage`；其餘 33 頁為 `WebPage`＋`BreadcrumbList`；問答答案頁另含 `FAQPage` 與 `dateModified`（查核日期）；臨床衛教頁標記「台灣執業聽力師」審定（`/privacy` 不標）；非公開頁面不輸出 JSON-LD。
   - 輸出前將 `<`、`>`、`&` 轉成 `\u003c`、`\u003e`、`\u0026`，避免提早關閉 `<script>` 標籤；`test_content_security_policy.py` 與 `test_pages.py` 將非執行資料塊 `application/ld+json` 與 `application/json` 採一致排除規則。

## 驗證結果

- 修正前先於 `screening/tests/test_feedback.py` 補上重現測試，確認開啟 `/feedback?page=index&next=%2F` 時頁尾確實輸出嵌套連結 `/feedback?page=feedback&next=%2Ffeedback%3Fpage%3Dindex%26next%3D%252F`（5 項失敗）。修正後 `test_feedback` 63 項全數通過。
- 新增 `screening/tests/test_structured_data.py`，涵蓋首頁 `WebSite`／`Organization`、全站 34 個公開頁面的合法 JSON-LD 與 `BreadcrumbList`、全問答頁 `FAQPage` 與查核日期、`/privacy` 不標臨床審定、帶查詢參數時維持標準網址、非公開頁面無 JSON-LD、以及特殊字元跳脫。
- 全套後端測試：`python manage.py test --settings=config.test_settings --parallel` 3,395 項通過（1 skipped，0 失敗）。
- 格式與靜態檢查：`ruff check .` 0 問題，`ruff format --check .` 788 檔全數符合。
- 不需交叉審查（未涉及計分、門檻、動資料的 migration 或權限）。

## 上線後待辦

- 合併自動部署至 `https://tingpal.tw` 後，於 Google Search Console「Sitemap」重新提交 `sitemap.xml` 以同步最新 34 頁。
