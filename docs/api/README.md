# API 文件

[回文件首頁](../README.md)

- [OpenAPI schema](schema.yaml)：目前已保存的 API 格式，位置保持不變，供既有檢查流程使用。
- [Phase 3 歷史規格](../specs/phase-03/phase3.md)：唯讀 API 的需求與驗收依據。

## 端點

除了兩個訪客用的網址，全部需要登入，只回傳登入者自己的資料。IOI-HA 可以查題目、送出作答（多帶 `norm_token` 確認常模依據），但不在問卷列表和作答紀錄裡。完整規格見 [`schema.yaml`](schema.yaml)。

| 方法與網址 | 用途 |
|---|---|
| `GET /api/questionnaires/` | 問卷列表與分級說明 |
| `GET /api/questionnaires/{id}/` | 單份問卷的題目與選項 |
| `GET /api/submissions/` | 自己的作答紀錄（cursor 分頁，新的在前） |
| `POST /api/submissions/` | 送出作答（需要 `Idempotency-Key` header） |
| `GET /api/submissions/{id}/` | 單筆結果與作答明細 |
| `POST /api/audiograms/` | 新增聽力圖（需要 `Idempotency-Key` header） |
| `GET`／`PUT /api/audiograms/{id}/` | 單張聽力圖；`PUT` 整張取代 |
| `POST /api/guest-scores/` | 不用登入：替訪客的 HHIE-S、HHIA-S 計分，什麼都不存（同一來源每小時 40 次） |
| `POST /api/guest-counts/` | 不用登入：小卡落點、首頁兩個門、從「傳給他」打開，替當月計數加一 |
| `GET /api/schema/` | OpenAPI schema |
