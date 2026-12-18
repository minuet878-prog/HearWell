# 助聽器補助頁 SEO 合併（#846）

日期：2026-12-18。基準：`7c0d101b`（origin/main）；分支：`feat/846-subsidy-seo-merge`。

狀態：2026-12-18 本人回覆「驗收通過」。自動測試全過。沒碰計分、分級、門檻、migration、權限，所以不需要交叉審查。沒有操作真實資料。

## 做了什麼

- 問答頁 `/qa/hearing-aid-subsidy` 移出公開頁面：照常能開、問答小助手照常用、主題頁照常列；但標頭帶 `noindex`，沒有 description、canonical，也不在 sitemap。
- 試算頁 `/guide/subsidy` 的搜尋標題改成「助聽器補助試算：回答幾題，算出您最多可以拿多少｜聽伴」，描述的「算算看」改成「算出」；對照表 C8 列同步改。
- 九號表章節：錨點 `without-certificate` 的小標題改成「沒有身障證明，長輩還有什麼補助？」；頁首「補助檢核」那行下面加一行「想先算算可以拿多少？可以用補助試算。」
- 試算頁、補助檢核頁：題目上方加「助聽器補助怎麼申請」，連到九號表章節；作答中、看結果時都在。
- 九號表章節、補助檢核的搜尋標題和描述不變；既有連結文字都不變。

## 驗收對照

勾選代表自動驗證，不代替本人操作確認。

| # | 驗收條件 | 驗證 | 證據 |
|---|---|---|---|
| 1 | 問答頁能開、有相關問題，但不給收錄（沒登入、登入都一樣） | ✅ 自動 | `screening/tests/test_public_pages.py:42` |
| 2 | 問答頁不在 sitemap，另外三頁還在 | ✅ 自動 | `screening/tests/test_sitemap.py:56` |
| 3 | 主題頁照常列出這題 | ✅ 自動（既有） | `screening/tests/test_qa_topics.py:54` |
| 4 | 其他問答頁照常是公開頁面 | ✅ 自動 | `screening/tests/test_public_pages.py:87`、`screening/tests/test_search_titles.py`、`screening/tests/test_standards.py`（既有） |
| 5 | 試算頁的新標題、描述 | ✅ 自動 | `screening/tests/test_subsidy_estimate.py:665`；對照表 C8 由 `test_search_titles` 核對 |
| 6 | 九號表、補助檢核的標題不變 | ✅ 自動（既有） | `screening/tests/test_search_titles.py`（讀對照表 C、B 列） |
| 7 | 小標題改字、錨點不變 | ✅ 自動 | `screening/tests/test_guide_form_9.py:137`、`screening/tests/test_guide_redesign.py:131`、`e2e/main_flow.py:4239` |
| 7 | 「頁內的跳段清單也顯示同樣的字」 | ➖ 不適用 | 九號表章節沒有跳段清單，規格的這半句沒有東西可改 |
| 8 | 九號表加「補助試算」那行，在「補助檢核」那行後面 | ✅ 自動 | `screening/tests/test_guide_form_9.py:127` |
| 9 | 試算頁第一題、作答中、結果都有「助聽器補助怎麼申請」，在題目上方 | ✅ 自動 | `screening/tests/test_subsidy_estimate.py:652` |
| 10 | 補助檢核沒作答、看結果時都有這條連結 | ✅ 自動 | `screening/tests/test_family_subsidy_check.py:420` |
| 11 | 結果裡原有的連結文字、網址不變 | ✅ 自動（既有） | `screening/tests/test_family_subsidy_check.py:142`、`screening/tests/test_subsidy_estimate.py` |
| 12 | 手機、字放大兩倍時新連結不超出、好點 | ⚠️ 要人工 | 用頁面既有的 `tap-link`；桌機與 375px 寬截圖看過沒超出 |
| — | 上線 8 週後的成效 | ➖ 上線後看 | Search Console |

## 審查時發現、本人驗收時照現狀接受

- 主人 2026-11-12 定過「連到章節段落的連結文字＝該段標題」（`test_family_redesign.GuideLinkWordsTests`）。這次照規格保留補助檢核的「沒有身障證明怎麼辦？」，所以那條連結從檢查中拿掉、註明 #846。兩條規則現在不一致。
- 九號表章節自己的描述結尾還是「以及沒有身障證明怎麼辦」（規格說九號表描述不改，所以沒動）。
- 手機寬度下新小標題會斷在「長／輩」中間。

## 測試與審查

- 全部 Django 測試：3473 個通過（略過 1 個）。
- e2e：`HearingAidGuideTest` 的兩個九號表錨點測試通過。
- Ruff check、format 通過；CSS 大小測試通過。
- `scripts/visual_diff.py`：0 張不同。全站截圖沒涵蓋這三頁，所以這只證明導覽列、頁尾和其他頁沒變。
- `/mattpocock-skills:code-review`（Standards、Spec 兩軸）：改了檢核頁連結多加的 `no-print`、過時的註解、補登入狀態的斷言、對照表 D11 加註。
