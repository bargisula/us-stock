# 📈 US-STOCK Intelligence Pro

> 一個人就能用的機構級美股研究系統

![Python](https://img.shields.io/badge/Python-3.10+-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-009688?style=flat-square&logo=fastapi&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-embedded-003B57?style=flat-square&logo=sqlite&logoColor=white)
![Groq](https://img.shields.io/badge/AI-Groq%20LLaMA%203.3-F55036?style=flat-square)
![FRED](https://img.shields.io/badge/Data-FRED%20API-003366?style=flat-square)

---

機構投資人每天在用的工具——總體宏觀儀表板、景氣循環定位、個股估值河流圖、因子雷達、財經行事曆——現在打包成一個可以在你自己電腦上跑的單一應用。

---

## ✦ 核心功能

### 🌍 總體經濟儀表板
11 個關鍵宏觀指標即時追蹤，含前期數值對比與趨勢箭頭。FRED API 直連，6 小時快取更新。衰退機率以規則基礎模型計算，7 個條件獨立評分，hover 可見完整計分明細。

### 🧭 景氣循環四象限
Growth Score × Inflation Score 複合模型，結合 GDP、殖利率曲線、HY 利差、CPI 動態定位當前市場處於 **Goldilocks / Overheating / Stagflation / Recession** 哪個象限。

### 🤖 AI 宏觀情境分析
Groq LLaMA 3.3 每日生成三套情境（Base / Bull / Bear），語氣仿高盛宏觀研究報告。AI 先解釋**為什麼**市場在這個狀態，再談投資啟示——不是直接叫你買什麼。

### 🌊 PE 河流圖
個股歷史估值視覺化。5 條 PE 帶線基於股票自身歷史百分位（p10 / p50 / p90）動態計算，支援 2025E / 2026E EPS 假設輸入，一眼看出現在貴還是便宜。

### 📡 因子雷達（Factor Radar）
Value · Growth · Momentum · Quality · Risk 五維度評分，0–10 分，資料來自 yfinance 財務報表自動計算。機構在配置「因子」，你現在也可以。

### 📅 財經行事曆
FRED API 動態抓取 CPI、NFP、GDP、PCE、PPI 等重要數據發布日，FOMC 日期硬編碼確保準確，自選股財報日 Finnhub 整合。顏色按事件類型區分，不再看漏重要數據。

### 📰 財經快訊 + AI 市場脈搏
多源新聞聚合，AI 每日生成四個維度收盤分析：權益市場 / 避險資產 / 商品能源 / 利率環境。

---

## 🏗️ 技術架構

```
後端          FastAPI (Python) · SQLAlchemy ORM · SQLite
前端          Single-page HTML · Chart.js · LightweightCharts · Vanilla JS
AI            Groq API (llama-3.3-70b-versatile)
總經資料      FRED API (11 個 Series)
市場資料      yfinance · Finnhub
快取          DB-level (6h/daily/monthly) + in-memory SimpleCache
```

---

## 🚀 快速開始

### 1. 安裝依賴

```bash
git clone https://github.com/bargisula/us-stock.git
cd us-stock
python -m venv venv
venv\Scripts\activate        # Windows
pip install -r requirements.txt
```

### 2. 設定環境變數

建立 `.env` 檔案：

```env
FRED_API_KEY=your_fred_key
GROQ_API_KEY=your_groq_key
FINNHUB_API_KEY=your_finnhub_key
FMP_API_KEY=your_fmp_key        # 選填，行事曆 fallback
```

> 🔑 **取得免費 API Key：**
> - FRED：[fred.stlouisfed.org/docs/api](https://fred.stlouisfed.org/docs/api/api_key.html)
> - Groq：[console.groq.com](https://console.groq.com)
> - Finnhub：[finnhub.io](https://finnhub.io)

### 3. 啟動

```bash
uvicorn main:app --reload
```

開啟瀏覽器 → `http://localhost:8000`

---

## 📂 專案結構

```
us-stock/
├── main.py              # FastAPI 後端，所有 API 端點與模型邏輯
├── index.html           # 單頁前端，完整 UI
├── methodology.html     # 系統方法論文件（模型邏輯、公式、變數定義）
├── requirements.txt     # Python 依賴
└── .env                 # API Keys（不 commit）
```

---

## 📖 方法論

完整的模型邏輯、計算公式與變數定義請見 [`methodology.html`](./methodology.html)：

- 衰退機率 7 條件評分模型
- 景氣循環四象限複合分數公式
- PE 河流圖歷史 TTM EPS 計算方式
- 因子雷達 5 個維度的評分門檻
- FRED Series ID 對應表
- 快取架構說明

---

## ⚠️ 免責聲明

本專案為個人投資研究工具，所有分析結果僅供參考，**不構成任何投資建議**。使用前請自行評估風險。

---

<p align="center">Built with FastAPI · Groq · FRED · yfinance</p>
