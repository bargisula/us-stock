# 美股分析儀表板升級路線圖 (Future Roadmap)

這份文件紀錄了 US Stock Dashboard 的後續優化方向，旨在將工具從「資訊顯示」提升至「專業投資決策輔助」。

## 一、 產業板塊分析 (Sector & Industry)
### 1. 產業漲跌熱力圖 (Sector Heatmap)
*   **目標**：監控資金流向，識別當前強勢與弱勢板塊。
*   **實作**：追蹤美股 11 大板塊代表性 ETF。
    *   XLK (科技), XLF (金融), XLV (醫療), XLE (能源), XLY (非必選消費), XLP (必選消費), XLI (工業), XLU (公用事業), XLB (材料), XLRE (房地產), XLC (通訊)。
*   **API**：新增 `/api/market/sectors` 回傳各 ETF 24H 漲跌幅。
*   **UI**：採用 Treemap 或矩形色塊網格，顏色深度代表漲跌幅度（深紅至深綠）。

### 2. 相對強度線 (Relative Strength Line)
*   **目標**：判斷個股是否跑贏大盤。
*   **實作**：在 K 線圖背景疊加一層淡淡的 S&P 500 (`^GSPC`) 或所屬板塊 ETF 的走勢線。
*   **公式**：`Stock Price / Market Index Price` 的比率曲線。

## 二、 基本面與事件驅動 (Fundamentals & Events)
### 1. 財報日曆 (Earnings Calendar)
*   **目標**：預防財報風險，掌握催化劑。
*   **數據**：抓取 `stock.calendar` 中的財報日期、預期 EPS、預期營收。
*   **UI**：在右側面板新增「關鍵事件」倒數。

### 2. 內部人持股與機構動向
*   **目標**：觀察大戶是否有撤退或加碼跡象。
*   **數據**：追蹤大股東持股比例變動 (Institutional Holders)。

## 三、 AI 智能化擴展 (AI Intelligence)
### 1. 財報季報 AI 總結
*   **目標**：將長達數十頁的季報內容縮減為 3 分鐘摘要。
*   **實作**：利用 Groq 分析財報摘要文本，產出：
    *   本季亮點 (Highlights)
    *   潛在隱憂 (Headwinds)
    *   管理層展望 (Guidance)

### 2. 多維度情緒評分
*   **目標**：綜合新聞、RSI、VIX 產出一個「綜合購買意願」分數。

## 四、 系統架構優化 (Technical Infrastructure)
### 1. 標籤化介面 (Tabbed UI)
*   隨著功能增加，單一畫面會過於擁擠。
*   **Tab A**: 個股分析 (現有功能)
*   **Tab B**: 市場概覽 (熱力圖、大盤數據)
*   **Tab C**: 投資筆記 (歷史紀錄查詢)

### 2. 後端快取機制 (Backend Caching)
*   **問題**：重複查詢相同股票或產業數據會浪費 API 額度並降低速度。
*   **解決**：使用記憶體快取 (InMemory Cache)，設定 5-10 分鐘有效效期。

---
*最後更新日期：2026年3月11日*
