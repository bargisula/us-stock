"""
熱錢羅盤 (Hot Money Compass) — FastAPI Router
GET /compass/status

三維度分析：
  溫度燈 — VIX (連3日 > 20 / 從高點回落 ≥ 15% 連 2 日) + 10Y 殖利率 5 日趨勢
  方向燈 — 11 板塊 ETF 估計資金流 (漲跌幅 × AUM)，判斷防禦/進攻輪動
  可信度燈 — 溫度與方向訊號一致性
Cache: 30 分鐘
"""
import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

import yfinance as yf
from fastapi import APIRouter

from utils.cache import market_cache

router = APIRouter(prefix="/compass", tags=["compass"])

CACHE_KEY = "compass_status"
CACHE_TTL = 30 * 60  # 30 minutes

# ── 參數 ───────────────────────────────────────────────────────────────────────
VIX_ALERT    = 20      # VIX 警戒線
VIX_DROP_PCT = 15      # 從 20 日高點回落 ≥ 15% 視為回落訊號
VIX_CONSEC   = 2       # 需連續 ≥ 2 日低於回落閾值
YIELD_SLOPE  = 0.02    # 5 日斜率絕對值 > 0.02 視為趨勢

SECTOR_ETFS = [
    {"etf": "XLK",  "zh": "科技",     "type": "offensive"},
    {"etf": "XLF",  "zh": "金融",     "type": "offensive"},
    {"etf": "XLV",  "zh": "醫療",     "type": "defensive"},
    {"etf": "XLY",  "zh": "非必需消費","type": "offensive"},
    {"etf": "XLI",  "zh": "工業",     "type": "neutral"},
    {"etf": "XLC",  "zh": "通訊",     "type": "offensive"},
    {"etf": "XLP",  "zh": "必需消費", "type": "defensive"},
    {"etf": "XLE",  "zh": "能源",     "type": "neutral"},
    {"etf": "XLB",  "zh": "原物料",   "type": "neutral"},
    {"etf": "XLRE", "zh": "房地產",   "type": "defensive"},
    {"etf": "XLU",  "zh": "公用事業", "type": "defensive"},
]

LAMP_PRIORITY = {"red": 3, "yellow": 2, "green": 1, "grey": 0}


# ── 工具函數 ────────────────────────────────────────────────────────────────────

def _closes(ticker: str, period: str = "1mo") -> list:
    """取每日收盤價序列，最舊在前。"""
    try:
        hist = yf.Ticker(ticker).history(period=period)
        if hist.empty:
            return []
        return [float(v) for v in hist["Close"].dropna().tolist()]
    except Exception:
        return []


def _get_aum(ticker: str) -> tuple:
    try:
        return ticker, int(yf.Ticker(ticker).info.get("totalAssets", 0) or 0)
    except Exception:
        return ticker, 0


def _higher_lamp(a: str, b: str) -> str:
    return a if LAMP_PRIORITY.get(a, 0) >= LAMP_PRIORITY.get(b, 0) else b


# ── VIX 分析 ────────────────────────────────────────────────────────────────────

def _analyze_vix(closes: list) -> dict:
    if len(closes) < 5:
        return {"current": None, "lamp": "grey", "signal": "資料不足",
                "three_above": False, "recovery": False,
                "peak_20d": None, "drop_pct": None, "consec_below": 0}

    cur = closes[-1]

    # 規則①：連續 3 日 VIX > 警戒線
    last3 = closes[-3:] if len(closes) >= 3 else closes
    three_above = all(v > VIX_ALERT for v in last3)

    # 規則②：從 20 日高點回落 ≥ VIX_DROP_PCT%，且連續 ≥ VIX_CONSEC 日
    window = closes[-20:] if len(closes) >= 20 else closes
    peak = max(window)
    drop_pct = (peak - cur) / peak * 100 if peak > 0 else 0
    threshold_val = peak * (1 - VIX_DROP_PCT / 100)

    consec = 0
    for v in reversed(closes[-10:]):
        if v <= threshold_val:
            consec += 1
        else:
            break

    recovery = drop_pct >= VIX_DROP_PCT and consec >= VIX_CONSEC

    if three_above:
        lamp  = "red"
        signal = f"高位警戒（連3日 > {VIX_ALERT}）"
    elif recovery:
        lamp  = "green"
        signal = f"回落訊號（峰值 {peak:.1f} → 現 {cur:.1f}，降 {drop_pct:.1f}%，連 {consec} 日）"
    elif cur > VIX_ALERT:
        lamp  = "yellow"
        signal = f"高位鈍化（{cur:.1f}，尚未明顯回落）"
    else:
        lamp  = "green"
        signal = f"溫和區間（{cur:.1f}）"

    return {
        "current":    round(cur, 2),
        "peak_20d":   round(peak, 2),
        "drop_pct":   round(drop_pct, 1),
        "consec_below": consec,
        "three_above": three_above,
        "recovery":   recovery,
        "signal":     signal,
        "lamp":       lamp,
    }


# ── 10Y 殖利率分析 ───────────────────────────────────────────────────────────────

def _analyze_yield(closes: list) -> dict:
    if len(closes) < 6:
        return {"current": None, "lamp": "grey", "trend": "資料不足", "slope_5d": None}

    cur   = closes[-1]
    slope = (closes[-1] - closes[-6]) / 5  # 每日平均變動

    if slope > YIELD_SLOPE:
        lamp, trend = "red",    "持續走高"
    elif slope < -YIELD_SLOPE:
        lamp, trend = "green",  "走弱轉折"
    else:
        lamp, trend = "yellow", "平盤整理"

    return {
        "current":  round(cur, 3),
        "slope_5d": round(slope, 4),
        "trend":    trend,
        "lamp":     lamp,
    }


# ── ETF 資金流分析 ───────────────────────────────────────────────────────────────

def _analyze_etf_flows() -> dict:
    symbols = [s["etf"] for s in SECTOR_ETFS]

    # 批次取價格（一次 API）
    pct_map: dict = {}
    try:
        df = yf.download(" ".join(symbols), period="5d", auto_adjust=True, progress=False)
        close_df = df["Close"]
        for ticker in symbols:
            try:
                col = close_df[ticker].dropna()
                if len(col) >= 2:
                    pct_map[ticker] = float((col.iloc[-1] / col.iloc[-2] - 1) * 100)
            except Exception:
                pass
    except Exception:
        pass

    # 並行取 AUM
    aum_map: dict = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futures = {ex.submit(_get_aum, t): t for t in symbols}
        for f in as_completed(futures):
            t, aum = f.result()
            aum_map[t] = aum

    # 計算估計資金流
    rows = []
    for cfg in SECTOR_ETFS:
        ticker = cfg["etf"]
        pct = pct_map.get(ticker)
        if pct is None:
            continue
        aum = aum_map.get(ticker, 0)
        flow_m = round(pct / 100 * aum / 1e6, 0)  # 百萬美元
        rows.append({
            "etf":      ticker,
            "zh":       cfg["zh"],
            "type":     cfg["type"],
            "pct_change": round(pct, 2),
            "aum_b":    round(aum / 1e9, 1),
            "flow_m":   flow_m,
        })

    rows.sort(key=lambda x: x["flow_m"], reverse=True)

    # 輪動方向判斷
    top3_types    = [r["type"] for r in rows[:3]]
    bottom3_types = [r["type"] for r in rows[-3:]]
    def_flow = sum(r["flow_m"] for r in rows if r["type"] == "defensive")
    off_flow  = sum(r["flow_m"] for r in rows if r["type"] == "offensive")

    if top3_types.count("defensive") >= 2 and bottom3_types.count("offensive") >= 2:
        rotation, rotation_zh, lamp = "defensive", "防禦性輪動", "red"
    elif off_flow > 0 and def_flow < 0:
        rotation, rotation_zh, lamp = "offensive", "進攻性輪動", "green"
    elif def_flow > 0 and off_flow < 0:
        rotation, rotation_zh, lamp = "defensive", "防禦性輪動", "red"
    else:
        rotation, rotation_zh, lamp = "mixed", "方向混沌", "yellow"

    return {
        "sectors":     rows,
        "rotation":    rotation,
        "rotation_zh": rotation_zh,
        "def_flow_m":  round(def_flow, 0),
        "off_flow_m":  round(off_flow, 0),
        "lamp":        lamp,
    }


# ── 可信度：三維一致性 ──────────────────────────────────────────────────────────

def _credibility(temp_lamp: str, flow_lamp: str, vix_recovery: bool) -> dict:
    reds   = [temp_lamp, flow_lamp].count("red")
    greens = [temp_lamp, flow_lamp].count("green")

    if reds == 2:
        lamp, label = "red",    "訊號收斂（一致看空）"
    elif greens == 2 and vix_recovery:
        lamp, label = "green",  "訊號收斂（一致看多）"
    elif greens >= 1 and vix_recovery:
        lamp, label = "yellow", "部分印證"
    else:
        lamp, label = "yellow", "訊號分歧"

    return {"lamp": lamp, "label": label}


# ── 總結判斷 ────────────────────────────────────────────────────────────────────

def _build_verdict(vix: dict, yld: dict, flow: dict, cred: dict) -> dict:
    temp_lamp = _higher_lamp(vix["lamp"], yld["lamp"])
    flow_lamp = flow["lamp"]
    cred_lamp = cred["lamp"]

    lamps     = [temp_lamp, flow_lamp, cred_lamp]
    red_count = lamps.count("red")
    recovery  = vix.get("recovery", False)
    yield_ok  = yld.get("lamp") in ("green", "yellow")

    if red_count >= 2:
        verdict, ready = "縮手觀望", False
        tool  = "提高現金比重，暫避槓桿 ETF（TQQQ）"
        color, icon = "#e53e3e", "🔴"
    elif recovery and yield_ok and flow_lamp != "red":
        verdict, ready = "留意進場時機", True
        tool  = "可小量試探 QQQ / SMH，設好止損位"
        color, icon = "#38a169", "🟢"
    elif red_count == 1:
        verdict, ready = "謹慎觀察", False
        tool  = "VOO 防禦過渡，避免集中進攻板塊"
        color, icon = "#d69e2e", "🟡"
    else:
        verdict, ready = "可持續持倉", True
        tool  = "維持 QQQ / SMH 部位，隨板塊輪動調整"
        color, icon = "#38a169", "🟢"

    vix_cur = vix.get("current", "—")
    yld_cur = yld.get("current", "—")

    summary = (
        f"VIX 目前 {vix_cur}（{vix.get('signal', '—')}）。"
        f"10Y 殖利率 {yld_cur}%，{yld.get('trend', '—')}。"
        f"板塊資金呈{flow.get('rotation_zh', '—')}，"
        f"防禦 {flow.get('def_flow_m', 0):+.0f}M / 進攻 {flow.get('off_flow_m', 0):+.0f}M USD。"
        f"三燈可信度：{cred.get('label', '—')}。"
    )

    return {
        "verdict": verdict,
        "ready":   ready,
        "tool":    tool,
        "summary": summary,
        "color":   color,
        "icon":    icon,
    }


# ── 主建構函數 ──────────────────────────────────────────────────────────────────

def _build_status() -> dict:
    vix_closes = _closes("^VIX")
    tnx_closes = _closes("^TNX")

    vix_data  = _analyze_vix(vix_closes)
    yld_data  = _analyze_yield(tnx_closes)
    flow_data = _analyze_etf_flows()

    # 附上近 30 日歷史供前端繪製線圖
    vix_data["history"] = [round(v, 2) for v in vix_closes[-30:]]
    yld_data["history"] = [round(v, 3) for v in tnx_closes[-30:]]

    temp_lamp = _higher_lamp(vix_data["lamp"], yld_data["lamp"])
    cred_data = _credibility(temp_lamp, flow_data["lamp"], vix_data.get("recovery", False))
    verdict   = _build_verdict(vix_data, yld_data, flow_data, cred_data)

    return {
        "temperature": {"vix": vix_data, "yield": yld_data, "lamp": temp_lamp},
        "direction":   flow_data,
        "credibility": cred_data,
        "verdict":     verdict,
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


# ── Endpoint ────────────────────────────────────────────────────────────────────

@router.get("/status")
async def compass_status(refresh: bool = False):
    """熱錢羅盤三維狀態。Cache 30min。"""
    if not refresh:
        cached = market_cache.get(CACHE_KEY)
        if cached:
            return cached
    result = _build_status()
    market_cache.set(CACHE_KEY, result, ttl=CACHE_TTL)
    return result
