# #808 聽伴公開唯讀 MCP 驗收紀錄

驗證的程式版本為 `add_mcp_support` 的 `7d4f0b64`。[規格 #808](https://github.com/minuet878-prog/HearWell/issues/808)

2026-11-30 本人決定先略過 Claude Code 審查，該輪因用量上限中斷。Gemini 複核兩項必修與獨立啟動修正，三項均通過。本機連線已驗證，待本人確認結果及 VPS 驗收。

## 本機測試結果

- `python manage.py test --settings=config.test_settings --parallel 4` 共執行 3,373 項，3,372 項通過。另有 1 項只在 Linux 執行的記憶體限制測試於 macOS 跳過。[跳過條件](../../screening/tests/test_apple_hearing_test.py#L107)

## 驗收對照

以下「通過」表示本機自動測試已有對應證據。VPS 上的網路、主機設定與部署流程須依部署指南實際驗證。

| # | 驗收項目 | 結果與證據 |
|---|---|---|
| 1 | 列出五支工具及輸入規格 | 通過。[HTTP 工具清單與輸入規格](../../screening/tests/test_mcp_server.py#L22) |
| 2 | 空參數先問證明，已有證明時接著詢問進度 | 通過。[補助首題與下一題](../../screening/tests/test_mcp_server.py#L376) |
| 3 | 完整條件回傳 10,000 元、下一步及來源，另核對進階型上限與低收入戶老人分支 | 通過。[試算金額、提醒、日期與各分支](../../screening/tests/test_mcp_server.py#L392) |
| 4 | 不合法的補助選項回傳驗證結果與可用選項 | 通過。[未知選項與空字串](../../screening/tests/test_mcp_server.py#L448) |
| 5 | 輔具中心支援台北別名、新竹分流及縣市列表 | 通過。[縣市名稱與分流](../../screening/tests/test_mcp_server.py#L181) |
| 6 | 顯示分機、撥號連結只含主號碼，附中心查詢頁 | 通過。[分機與撥號](../../screening/tests/test_mcp_server.py#L210) · [查詢頁](../../screening/tests/test_mcp_server.py#L191) |
| 7 | 依縣市、院名或兩者找鑑定醫院，回傳版本與筆數 | 通過。[篩選、可用縣市、零筆](../../screening/tests/test_mcp_server.py#L219) |
| 8 | 臨床 0 dB 納入四頻平均，回傳分級、類型、無反應狀態與語言香蕉區 | 通過。[臨床判讀](../../screening/tests/test_mcp_server.py#L297) · [無反應點](../../screening/tests/test_mcp_server.py#L343) |
| 9 | 自我測試接受 −19 dB 氣導，並說明身障鑑定無法估算 | 通過。[自我測試](../../screening/tests/test_mcp_server.py#L320) |
| 10 | 拒絕重複與不合法點位，區分資料不足 | 通過。[點位驗證](../../screening/tests/test_mcp_server.py#L357) · [資料不足](../../screening/tests/test_mcp_server.py#L351) |
| 11 | 臨床雙耳資料足夠時依原規則估算，呈現無反應的限制 | 通過。[比率與狀態](../../screening/tests/test_mcp_server.py#L309) · [無反應的限制](../../screening/tests/test_mcp_server.py#L343) |
| 12 | 輕度依生活影響分級給選配建議，已戴助聽器時回傳可否判讀 | 通過。[配戴狀況與生活影響分級](../../screening/tests/test_mcp_server.py#L329) |
| 13 | FAQ 支援問句、題目代碼及主題，命中時附來源及查核日期 | 通過。[既有答案、轉介與主題列表](../../screening/tests/test_mcp_server.py#L248) |
| 14 | 找不到答案時附題目與急症提醒，急症答案優先 | 通過。[題目列表與急症優先](../../screening/tests/test_mcp_server.py#L269) |
| 15 | 拒絕錯誤網域與未授權來源，允許的跨站回應無憑證，並加上 `noindex` | 通過。[網域、來源與標頭](../../screening/tests/test_mcp_server.py#L124) |
| 16 | 五支工具可在未初始化 Django 時呼叫，部署日誌不含輸入 | 獨立程序呼叫通過。[五支工具的獨立程序測試](../../screening/tests/test_mcp_server.py#L68)；實際部署日誌待驗 |
| 17 | VPS 可從外網列工具及呼叫補助試算，主站正常，超過限流回 `429` | 待 VPS 現場驗收。[外部驗收步驟](../deployment/mcp-service.md#3-從外部驗收) |
| 18 | MCP 未啟用時可正常部署，啟用後重啟服務並探測端點 | 兩種狀態與主腳本呼叫順序的本機測試通過，待 VPS 實際部署確認。[部署測試](../../screening/tests/test_deploy.py#L229) |

## 本機操作驗收

本人啟動本機服務後，Codex 實際連線至 `127.0.0.1:8765/mcp`，確認工具清單正好五支、回應帶有 `X-Robots-Tag: noindex`。空參數試算先問證明，帶入 `certificate=has` 後改問申請進度，輔具中心輸入「新竹」則要求選新竹市或新竹縣。

1. 從功能分支的終端機，以安裝專案依賴的 Python 執行 `python -m uvicorn screening.mcp_server.asgi:app --host 127.0.0.1 --port 8765`。
2. 在 MCP 用戶端加入位址 `http://127.0.0.1:8765/mcp`，使用 Streamable HTTP，確認列出五支工具。若使用瀏覽器版 Inspector，在啟動前以 `MCP_ALLOWED_ORIGINS` 設定 Inspector 頁面的來源。
3. 以空物件呼叫 `estimate_hearing_aid_subsidy`，應回 `needs_more_info`，接著詢問是否有身心障礙證明。再傳 `{"certificate":"has"}`，應接著詢問申請進度。
4. 以 `{"county":"新竹"}` 呼叫 `find_assistive_device_centres`，應提示新竹市與新竹縣兩個選項。
