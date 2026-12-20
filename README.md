<div align="center">

<img src="screening/static/screening/pwa/icon-192.png" alt="聽伴的標誌" width="96">

# 聽伴 tingpal

**給聽損者與家屬的聽力健康自我照護工具**

在家就能了解聽力、看懂結果，知道下一步該做什麼。

[![CI](https://github.com/minuet878-prog/HearWell/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/minuet878-prog/HearWell/actions/workflows/ci.yml)
![Python 3.13](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![Django 5.2](https://img.shields.io/badge/Django-5.2-092E20?logo=django&logoColor=white)
![React 19](https://img.shields.io/badge/React-19-20232A?logo=react)

**[開始使用 → tingpal.tw](https://tingpal.tw/)**

免費，不用註冊就能先做篩檢

</div>

| 首頁 | 篩檢結果 | 我的紀錄 | 了解聽力 |
|:---:|:---:|:---:|:---:|
| <img src="docs/images/home.png" alt="首頁：大約 3 分鐘、不用註冊就能開始篩檢" width="200"> | <img src="docs/images/result.png" alt="篩檢結果頁：分數、分級和白話說明" width="200"> | <img src="docs/images/records.png" alt="我的紀錄：最近一次分數與趨勢圖" width="200"> | <img src="docs/images/learn.png" alt="了解頁：聽損模擬、選配指引與家人專區" width="200"> |

<sub>畫面中的分數與紀錄都是示範資料。</sub>

## 為什麼做聽伴

台灣 65 歲以上長者約四成有失能性聽損[^1]，但從察覺聽力問題到尋求協助往往拖延多年，有研究指出可達 10 年[^2]。沒有處理的聽力損失與孤獨、社交孤立有關[^3]，也是可改變的失智風險因子之一[^4]。

聽伴由台灣的執業聽力師設計與開發，想縮短這段延遲：用標準化量表了解聽力對生活的影響，用白話說明結果，再陪著走完就醫、選配到配戴後的每一步。主要使用者是 65 歲以上的長輩，所以無障礙是基本要求，不是加分項。

> [!IMPORTANT]
> 聽伴的篩檢結果只是參考，不能取代醫師或聽力師的檢查和診斷。覺得聽力有問題，請找耳鼻喉科或聽力師。

## 可以做什麼

| 您的情況 | 聽伴能幫什麼 |
|---|---|
| **想了解自己的聽力** | 約 3 分鐘完成篩檢，馬上看到分級與建議；註冊後可以保存紀錄、看趨勢圖 |
| **有耳鳴** | 評估耳鳴對生活造成的困擾 |
| **打算配助聽器** | 六個章節的選配指引，從身障鑑定、補助申請到配戴後驗證 |
| **已經戴助聽器** | 評估助聽器的幫助與滿意度，比較戴與不戴的差別 |
| **擔心家人的聽力** | 不用註冊就能看溝通技巧、陪診清單與補助試算，並把篩檢傳給長輩 |

其他功能：

- **聽力圖**：在圖上點選輸入，或匯入 iPhone 聽力測試（AirPods Pro）的 PDF；自動算四頻平均與程度
- **聽力報告**：可以列印或存成 PDF，也能產生 7 天有效的連結分享給家人
- **聽損模擬**：聽聽看同一句話在不同聽損程度下的樣子
- **問答小助手**：答案由聽力師審定，用規則比對，不是 AI 生成
- **重測提醒**：自己打開才寄信
- **加到手機主畫面**：像 app 一樣開啟（PWA）

### 使用的量表

| 量表 | 評估什麼 | 題數 | 結果怎麼呈現 |
|---|---|:---:|---|
| HHIE-S（65 歲以上） | 聽力對生活的影響 | 10 | 總分，分三級 |
| HHIA-S（18–64 歲） | 聽力對生活的影響 | 10 | 總分，分三級 |
| SSQ12-TW | 日常聆聽能力 | 12 | 整體平均 |
| THI | 耳鳴造成的困擾 | 25 | 總分，分五級 |
| IOI-HA | 助聽器效益 | 7 | 逐題和常模比較 |
| SADL | 助聽器滿意度 | 15 | 整體與四個子量表的平均 |

## 隱私

聽力資料是健康資料，所以聽伴只收需要的：

- 出生年選填，只收年份；訪客的篩檢結果只留在自己的裝置上，7 天後失效
- 每個人只能看到自己的資料，查別人的紀錄一律回應「找不到」
- 隨時可以下載自己的全部資料，或刪除帳號與全部資料
- 錯誤監控不送作答、表單或使用者資料

完整內容見網站的[隱私權說明](https://tingpal.tw/privacy)。

## 技術架構

```mermaid
flowchart LR
    B["瀏覽器<br/>Django template ＋ React"] --> N["Nginx"]
    A["AI 助手"] -->|"/mcp"| N
    N --> D["Django ＋ DRF<br/>Gunicorn"]
    N --> M["MCP 服務<br/>唯讀、不連資料庫"]
    D --> P[("PostgreSQL")]
```

| 層 | 使用 |
|---|---|
| 後端 | Python 3.13、Django 5.2、Django REST Framework、drf-spectacular（OpenAPI） |
| 資料庫 | PostgreSQL 18 |
| 前端 | Django template、Tailwind CSS v4、React 19、Recharts、Vite |
| 品質 | Django test、Vitest、Playwright、Ruff、GitHub Actions |
| 維運 | VPS（Nginx、Gunicorn、systemd）、Sentry、Resend |

幾個主要的設計決定：

- **無障礙優先**：基礎字級 18px、一律用 `rem`，觸控目標至少 44 × 44 px，並用 axe-core 依 WCAG AA 量測。見[無障礙基準](docs/accessibility/accessibility_baseline.md)。
- **計分只用規則，不用 AI**：門檻寫在問卷定義檔，總分每次從作答即時計算，網頁和 API 走同一條計算路徑。見[計分決策](docs/decisions/scoring.md)。
- **漸進式前端**：一般頁面用 Django template，互動多的頁面才用 React；同源部署、沿用 session 登入。見[架構決策](docs/decisions/architecture.md)。
- **重送不會重複存**：送出作答的 API 要求帶 `Idempotency-Key`，網路重試不會存成兩筆。見[送出作答規格](docs/specs/phase-05/phase5_api_submit.md)。

更多決策與取捨記在 [`docs/adr/`](docs/adr/)。

## 給開發者的介面

- **REST API**：問卷、作答與聽力圖。除了兩個訪客端點，都要登入，且只回傳自己的資料。見 [API 文件](docs/api/README.md)與 [OpenAPI schema](docs/api/schema.yaml)。
- **MCP 服務**：`https://tingpal.tw/mcp`，讓支援 [MCP](https://modelcontextprotocol.io/) 的 AI 助手查詢補助試算、輔具中心、鑑定醫院、聽力圖判讀與常見問答。公開唯讀、不碰個人資料。見 [ADR 0088](docs/adr/0088-public-read-only-mcp-server.md)。

## 本機開發

需要 Python 3.13、Node.js 24（版本見 `.node-version`）和 Docker。

1. 取得程式碼、建立虛擬環境、安裝套件

   ```bash
   git clone https://github.com/minuet878-prog/HearWell.git
   cd HearWell
   python3.13 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements-dev.txt
   npm ci --prefix frontend
   ```

   `requirements-dev.txt` 包含正式環境的套件，再加上開發用的 debug-toolbar、ruff 和 playwright。

2. 啟動 PostgreSQL 容器（版本與正式環境一致，為 18）

   ```bash
   docker run -d --name hearwell-db \
     -e POSTGRES_USER=hearwell \
     -e POSTGRES_PASSWORD=password \
     -e POSTGRES_DB=hearwell_dev \
     -p 127.0.0.1:5432:5432 \
     -v hearwell-pgdata:/var/lib/postgresql \
     postgres:18
   ```

   - 連接埠只綁定 `127.0.0.1`，區域網路上的其他裝置連不到資料庫
   - 資料存在 `hearwell-pgdata` volume，容器停止或重建都不會遺失
   - PostgreSQL 18 起，volume 要掛在 `/var/lib/postgresql`，不是舊版的 `/var/lib/postgresql/data`

3. 設定環境變數

   ```bash
   cp .env.example .env
   ```

   範本的預設值可以直接在本機使用。Google、LINE 登入等選填設定見[環境變數說明](docs/deployment/README.md#環境變數)。

4. 建置前端、建立資料表、載入問卷、建立管理員

   ```bash
   npm run build --prefix frontend
   python manage.py migrate
   python manage.py loaddata questions_fixture.json
   python manage.py seed_questionnaires
   python manage.py createsuperuser
   ```

5. 啟動開發伺服器

   ```bash
   python manage.py runserver
   ```

   打開 <http://127.0.0.1:8000/> 就能看到網站。

電腦重開機後，用 `docker start hearwell-db` 重新啟動資料庫。改了 `frontend/` 的程式碼，要重新建置才會出現在頁面上。

### 測試與檢查

```bash
# 後端測試
python manage.py test --settings=config.test_settings --parallel

# 前端測試
npm test --prefix frontend

# 端對端測試（先建置前端；第一次要先執行 python -m playwright install chromium）
python manage.py test --settings=config.test_settings e2e.main_flow --parallel 4

# 程式碼檢查與格式
ruff check .
ruff format --check .
```

### 專案結構

```text
config/       Django 設定
screening/    主要的 app：model、view、API、問卷定義、模板與後端測試
frontend/     React 元件、樣式與前端測試
e2e/          Playwright 端對端測試
scripts/      部署與維護腳本
docs/         決策、規格、驗證紀錄與維運文件
```

產品原名 HearWell，repo、資料庫和服務這些內部名稱沿用舊名（[ADR 0039](docs/adr/0039-renamed-to-tingpal.md)）。

## 文件

| 想了解什麼 | 文件 |
|---|---|
| 所有文件的入口 | [文件總覽](docs/README.md) |
| 目前進度與待辦 | [Roadmap](docs/roadmap.md) |
| 資料表與關係 | [資料模型](docs/architecture/data-model.md) |
| 部署、環境變數與維運 | [部署參考](docs/deployment/README.md) |
| 程式碼規範 | [CODING_STANDARDS.md](CODING_STANDARDS.md) |
| 設計規範 | [DESIGN.md](DESIGN.md) |
| 專案用語 | [GLOSSARY.md](GLOSSARY.md) |

## 意見與回報

- 使用上的問題或建議：[意見回饋](https://tingpal.tw/feedback)，可以匿名
- 程式問題：[GitHub Issues](https://github.com/minuet878-prog/HearWell/issues)，請不要貼上個人資料或聽力紀錄

## 授權

本專案目前沒有附開源授權條款，程式碼公開供閱讀與參考；要使用、修改或散布請先聯絡作者。各量表的著作權屬於原作者與譯者，不在本專案的授權範圍內。

## 參考資料

[^1]: 財團法人PSA華科慈善基金會（2019）。台灣最大規模高齡聽力篩檢報告。2016–2019 年篩檢 9,055 人；失能性聽損定義為好耳平均聽閾大於 40 dB HL；為篩檢資料，非全國隨機抽樣。<https://www.psa.org.tw/en/?p=7910>
[^2]: Davis A, Smith P, Ferguson M, Stephens D, Gianopoulos I. Acceptability, benefit and costs of early screening for hearing disability: a study of potential screening tests and models. *Health Technol Assess.* 2007;11(42).
[^3]: Shukla A, et al. Hearing loss, loneliness, and social isolation: a systematic review. *Otolaryngol Head Neck Surg.* 2020;162(5):622–633. doi:[10.1177/0194599820910377](https://doi.org/10.1177/0194599820910377)
[^4]: Livingston G, Huntley J, Liu KY, et al. Dementia prevention, intervention, and care: 2024 report of the Lancet standing Commission. *Lancet.* 2024;404(10452):572–628. doi:[10.1016/S0140-6736(24)01296-0](https://doi.org/10.1016/S0140-6736(24)01296-0)
