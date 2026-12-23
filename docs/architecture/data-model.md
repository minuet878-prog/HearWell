# 資料模型

[回文件首頁](../README.md)

`User` 繼承 Django 的 `AbstractUser`。外鍵（含 `AidAndSubsidy` 的一對一）都是 `PROTECT`（有作答紀錄的資料不能被連帶刪除），例外是 `norm_basis`（`RESTRICT`）和聽力圖的點（跟著聽力圖刪）；刪除帳號一律走 `User.delete_with_data()`，在一個交易裡由下往上刪。
總分不存欄位，由 `Submission` 用一次 `aggregate` 即時算出總分與分項。

```mermaid
erDiagram
User {
    int birth_year "選填，西元年"
}

Questionnaire {
    int id PK
    string questionnaire_name
    string code "hhie-s、hhia-s、ssq12-tw、thi、ioi-ha、sadl"
}

Question {
    int id PK
    int questionnaire FK
    int question_number
    string question_text
    string category "emotional、social 或空白"
}

Submission {
    int id PK
    int user FK
    int questionnaire FK
    timestamp created_at
    bool wearing_hearing_aid "有戴、沒戴、未記錄"
    string norm_group "IOI-HA 專用"
    int norm_basis FK "IOI-HA 分組依據的 HHIE-S／HHIA-S"
    uuid idempotency_key "API 防重複送出"
}

Answer {
    int id PK
    int submission FK
    int question FK
    int score "SSQ12-TW、SADL 的不適用存成空值"
}

ReportComparison {
    int id PK
    int user FK
    int questionnaire FK "每人每份問卷一組"
    int unaided FK "沒戴的那次"
    int aided FK "有戴的那次"
}

Audiogram {
    int id PK
    int user FK
    date tested_on
    string source "聽力檢查、自我測試"
    string entry "自己標、Apple PDF 匯入"
    timestamp created_at
    uuid idempotency_key "API 防重複送出"
}

AudiogramPoint {
    int id PK
    int audiogram FK "CASCADE"
    string ear "right、left"
    string conduction "air、bone"
    int frequency
    int db
    bool no_response
    bool masked "只影響畫法"
}

Consent {
    int id PK
    int user FK
    int version "隱私權說明版本"
    timestamp agreed_at
}

ReportShare {
    int id PK
    int user FK
    string token
    timestamp created_at
    timestamp expires_at "7 天"
    timestamp revoked_at "取消時間"
    int open_count
    timestamp last_opened_at
}

AidAndSubsidy {
    int id PK
    int user FK "一人一筆"
    string certificate "身障證明：有、申請中、不申請"
    bool form_9_done "九號表"
    bool notice_received "核定公文"
    string approved_ears "核定單耳或雙耳"
    date fitted_on "現在這副開始戴的日期"
    string ear "左、右、雙耳"
    string subsidy "身障補助或其他"
    string level "助聽器等級，只在用身障補助時存"
    bool form_25_done "二十五號表"
}

GuideChapterView {
    int id PK
    int user FK
    string chapter "選配指引章節"
    timestamp first_viewed_at "第一次看的時間"
}

SignInMethod {
    int id PK
    int user FK
    string provider "google、line"
    string subject "對方給的代號，不存 token"
    timestamp created_at
    bool used_to_register "用它註冊的"
}

TodoTick {
    int id PK
    int user FK
    string key "照顧旅程的待辦"
    int round_key "第幾輪（重測、換新機重來）"
    timestamp ticked_at
}

RetestReminder {
    int id PK
    int user FK "一人一筆"
    bool enabled "預設不寄"
    date enabled_on
    string cancel_token "不用登入的取消連結"
}

RetestReminderSent {
    int id PK
    int user FK
    date due_on "同一次到期只寄一封"
    timestamp sent_at
    int attempts
    date last_failed_on
}

BenefitReminder {
    int id PK
    int user FK "一人一筆"
    bool enabled "預設不寄"
    date enabled_on
    string cancel_token "不用登入的取消連結"
}

BenefitReminderSent {
    int id PK
    int user FK
    date due_on "戴助聽器滿 3 個月那天，只寄一封"
    timestamp sent_at
    int attempts
    date last_failed_on
}

User ||--o{ Submission : "填寫"
Questionnaire ||--o{ Question : "包含"
Questionnaire ||--o{ Submission : "作答"
Submission ||--o{ Answer : "紀錄"
Question ||--o{ Answer : "對應"
Submission |o--o{ Submission : "norm_basis"
User ||--o{ ReportComparison : "選擇"
Questionnaire ||--o{ ReportComparison : "比較"
Submission ||--o{ ReportComparison : "unaided、aided"
User ||--o{ Audiogram : "輸入"
Audiogram ||--o{ AudiogramPoint : "包含"
User ||--o{ Consent : "同意"
User ||--o{ ReportShare : "分享"
User ||--o| AidAndSubsidy : "填寫"
User ||--o{ GuideChapterView : "看過"
User ||--o{ SignInMethod : "登入方式"
User ||--o{ TodoTick : "打勾"
User ||--o| RetestReminder : "提醒設定"
User ||--o{ RetestReminderSent : "寄出紀錄"
User ||--o| BenefitReminder : "助聽器效益提醒設定"
User ||--o{ BenefitReminderSent : "寄出紀錄"
```

不連到帳號的資料表（匿名，不在「下載我的資料」裡，刪除帳號時也不受影響）：

| 資料表 | 存什麼 |
|---|---|
| `GuestMonth` | 訪客月計數：每月訪客完成與保存次數、小卡、首頁兩個門、從「傳給他」打開、寄出提醒信 |
| `QuestionLog` | 問答小助手打字的問句與對到哪一題，90 天清除 |
| `QuestionLogMonth` | 問答小助手每月的提問數與沒對到的原因，清除前先計入 |
| `Feedback` | 意見回饋：內容、選填 email、從哪一種頁面送出，90 天清除 |
| `FeedbackNotice` | 每天第一則回饋寄通知信的紀錄 |
| `ImportFailureMonth` | iPhone 聽力測試 PDF 匯入失敗的每月次數，依原因分 |
