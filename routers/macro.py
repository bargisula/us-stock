import datetime
import json
import re
import yfinance as yf
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from utils.cache import market_cache
from utils.ai_helpers import ask_ai

router = APIRouter()


# ---------------------------------------------------------------------------
# Helper: calculate_recession_prob
# ---------------------------------------------------------------------------

def calculate_recession_prob(macro_list):
    score = 0
    m = {i['key']: i for i in macro_list}
    if m.get('Yield Curve (10Y-2Y)', {}).get('value', 0) < 0: score += 20
    if m.get('Yield Curve (10Y-2Y)', {}).get('value', 0) < -0.5: score += 10
    if m.get('HY Spread', {}).get('value', 0) > 500: score += 20
    if m.get('VIX', {}).get('value', 0) > 25: score += 10
    if m.get('CPI', {}).get('value', 0) > 3.5: score += 10
    if m.get('Unemployment Rate', {}).get('value', 0) > 5.0: score += 15
    if m.get('Jobless Claims', {}).get('value', 0) > m.get('Jobless Claims', {}).get('prev', 0): score += 15
    return min(score, 100)


# ---------------------------------------------------------------------------
# Helper: get_macro_overview_data (shared with market.py via import)
# ---------------------------------------------------------------------------

async def get_macro_overview_data():
    import os
    FRED_API_KEY = os.getenv("FRED_API_KEY")
    if not FRED_API_KEY:
        return []
    from fredapi import Fred
    fred = Fred(api_key=FRED_API_KEY)

    from database import SessionLocal, MacroCache
    db = SessionLocal()
    # Check cache (6 hours)
    recent = db.query(MacroCache).filter(
        MacroCache.fetched_at > datetime.datetime.utcnow() - datetime.timedelta(hours=6)
    ).all()
    if len(recent) >= 10:
        res = []
        for r in recent:
            res.append({"key": r.indicator_key, "value": r.value, "prev": r.prev_value, "unit": r.unit, "date": r.release_date})
        db.close()
        return res

    indicators = {
        "GDP": "A191RL1Q225SBEA", "Retail Sales": "RSXFS", "Jobless Claims": "ICSA",
        "Unemployment Rate": "UNRATE", "CPI": "CPIAUCSL", "Core PCE": "PCEPILFE",
        "Fed Funds Rate": "FEDFUNDS", "Yield Curve (10Y-2Y)": "T10Y2Y",
        "HY Spread": "BAMLH0A0HYM2", "M2 Growth": "M2SL"
    }

    results = []
    new_db_items = []

    for name, code in indicators.items():
        try:
            series = fred.get_series(code)
            if series.empty:
                continue

            cur_val = series.iloc[-1]
            prev_val = series.iloc[-2] if len(series) > 1 else cur_val

            if name in ["CPI", "Core PCE", "PPI"] or cur_val > 20:
                if len(series) > 12:
                    v_now = series.iloc[-1]
                    v_12m_ago = series.iloc[-13]
                    cur_val = ((v_now / v_12m_ago) - 1) * 100

                    if len(series) > 13:
                        v_prev = series.iloc[-2]
                        v_13m_ago = series.iloc[-14]
                        prev_val = ((v_prev / v_13m_ago) - 1) * 100
                    else:
                        prev_val = cur_val

            unit = "%" if name in ["GDP", "Unemployment Rate", "CPI", "Core PCE", "Fed Funds Rate", "Yield Curve (10Y-2Y)", "M2 Growth"] else "Bps" if name == "HY Spread" else "K"
            rel_date = series.index[-1].strftime("%Y-%m-%d")

            new_db_items.append(MacroCache(indicator_key=name, value=float(cur_val), prev_value=float(prev_val), unit=unit, release_date=rel_date))
            results.append({"key": name, "value": float(cur_val), "prev": float(prev_val), "unit": unit, "date": rel_date})
        except:
            continue

    # Add yfinance macro
    yf_macro = {"VIX": "^VIX", "USD Index": "DX-Y.NYB", "S&P 500": "^GSPC"}
    for name, sym in yf_macro.items():
        try:
            t = yf.Ticker(sym)
            h = t.history(period="5d")
            cur = h['Close'].iloc[-1]
            prev = h['Close'].iloc[-2]
            new_db_items.append(MacroCache(indicator_key=name, value=float(cur), prev_value=float(prev), unit="pts"))
            results.append({"key": name, "value": float(cur), "prev": float(prev), "unit": "pts", "date": datetime.date.today().strftime("%Y-%m-%d")})
        except:
            continue

    if len(results) >= 5:
        db.query(MacroCache).delete()
        for item in new_db_items:
            db.add(item)
        db.commit()
    else:
        cached = db.query(MacroCache).all()
        if cached:
            results = [{"key": r.indicator_key, "value": r.value, "prev": r.prev_value, "unit": r.unit, "date": r.release_date} for r in cached]

    db.close()
    return results


# ---------------------------------------------------------------------------
# GET /macro/overview
# ---------------------------------------------------------------------------

@router.get("/macro/overview")
async def get_macro_overview():
    data = await get_macro_overview_data()
    for d in data:
        status = "yellow"
        v = d['value']
        k = d['key']
        if k == "Yield Curve (10Y-2Y)":
            if v > 0: status = "green"
            elif v < -0.5: status = "red"
        elif k == "CPI":
            if v < 2.5: status = "green"
            elif v > 4.0: status = "red"
        elif k == "Unemployment Rate":
            if v < 4.5: status = "green"
            elif v > 5.5: status = "red"
        elif k == "HY Spread":
            if v < 400: status = "green"
            elif v > 600: status = "red"
        elif k == "VIX":
            if v < 20: status = "green"
            elif v > 30: status = "red"
        d['status'] = status
    return data


# ---------------------------------------------------------------------------
# GET /macro/scenarios
# ---------------------------------------------------------------------------

@router.get("/macro/scenarios")
async def get_macro_scenarios():
    from database import SessionLocal, MacroScenarioCache
    now_utc = datetime.datetime.utcnow()
    tw_now = now_utc + datetime.timedelta(hours=8)
    today_str = tw_now.strftime("%Y-%m-%d") if tw_now.hour >= 8 else (tw_now - datetime.timedelta(days=1)).strftime("%Y-%m-%d")

    db = SessionLocal()
    cached = db.query(MacroScenarioCache).filter(MacroScenarioCache.generated_date == today_str).first()
    if cached and cached.macro_ai_summary is not None and cached.gdp_value is not None:
        res = {
            "date": today_str,
            "quadrant": cached.regime_quadrant,
            "description": cached.regime_description,
            "recession_prob": cached.recession_probability,
            "scenarios": {
                "base": json.loads(cached.scenario_base_json),
                "bull": json.loads(cached.scenario_bull_json),
                "bear": json.loads(cached.scenario_bear_json)
            },
            "gdp_value": cached.gdp_value,
            "cpi_value": cached.cpi_value,
            "macro_ai_summary": cached.macro_ai_summary,
            "is_cached": True
        }
        db.close()
        return res
    if cached:
        db.delete(cached)
        db.commit()

    macro_data = await get_macro_overview_data()
    prob = calculate_recession_prob(macro_data)

    m = {i['key']: i for i in macro_data}
    gdp_val = float(m.get('GDP', {}).get('value', 0))
    cpi_val = float(m.get('CPI', {}).get('value', 0))
    g_mom = "up" if gdp_val > 2 else "down"
    i_mom = "up" if cpi_val > 3 else "down"

    quadrant = "Expansion"
    if g_mom == "up" and i_mom == "down": quadrant = "Goldilocks (Expansion)"
    elif g_mom == "up" and i_mom == "up": quadrant = "Overheating"
    elif g_mom == "down" and i_mom == "up": quadrant = "Stagflation"
    elif g_mom == "down" and i_mom == "down": quadrant = "Recovery/Slump"

    macro_str = "\n".join([f"- {d['key']}: {d['value']} {d['unit']}" for d in macro_data])
    prompt = f"""你是資深宏觀策略分析師。以下是當前美國總體經濟指標數據：
{macro_str}

當前景氣循環定位：{quadrant}
衰退機率估算：{prob}%

請生成三個未來 12 個月的情境分析，以繁體中文回應，語氣如高盛宏觀研究報告。
嚴格以 JSON 格式返回：
{{
  "base": {{ "probability": 60, "title": "...", "description": "...", "sp500_return": "+8% ~ +12%", "key_risk": "..." }},
  "bull": {{ "probability": 25, "title": "...", "description": "...", "sp500_return": "+15% ~ +20%", "key_risk": "..." }},
  "bear": {{ "probability": 15, "title": "...", "description": "...", "sp500_return": "-15% ~ -25%", "key_risk": "..." }}
}}"""

    ai_res = ask_ai(prompt, "專業宏觀策略分析師")
    json_match = re.search(r'\{.*\}', ai_res, re.DOTALL)
    if not json_match:
        raise HTTPException(status_code=500, detail="AI Format Error")
    data = json.loads(json_match.group())

    summary_prompt = f"""你是資深宏觀策略師。以下是美國當前總體經濟指標：
{macro_str}
景氣循環定位：{quadrant}，衰退機率：{prob}%

請用繁體中文，分兩層次連貫敘述（不使用條列）：
【第一層】引用至少兩個具體數據，解釋當前宏觀環境呈現何種特徵，以及形成這種狀態的原因（例如：因GDP成長動能趨緩而CPI仍維持高位，顯示經濟陷入滯脹格局）。
【第二層】基於以上宏觀環境分析，說明對資產配置與投資策略的啟示。
全文 3-4 句，130字以內，語氣如高盛宏觀研究報告，不使用條列或標題。"""
    macro_ai_summary = ask_ai(summary_prompt, "資深宏觀策略師")

    new_cache = MacroScenarioCache(
        generated_date=today_str,
        regime_quadrant=quadrant,
        regime_description=f"基於成長與通膨動能的定位，當前處於 {quadrant} 象限。",
        recession_probability=float(prob),
        scenario_base_json=json.dumps(data['base'], ensure_ascii=False),
        scenario_bull_json=json.dumps(data['bull'], ensure_ascii=False),
        scenario_bear_json=json.dumps(data['bear'], ensure_ascii=False),
        gdp_value=gdp_val,
        cpi_value=cpi_val,
        macro_ai_summary=macro_ai_summary
    )
    db.add(new_cache)
    db.commit()
    db.refresh(new_cache)

    res = {
        "date": today_str,
        "quadrant": quadrant,
        "description": new_cache.regime_description,
        "recession_prob": prob,
        "scenarios": data,
        "gdp_value": gdp_val,
        "cpi_value": cpi_val,
        "macro_ai_summary": macro_ai_summary,
        "is_cached": False,
        "generated_at": new_cache.generated_at.strftime("%H:%M")
    }
    db.close()
    return res


# ── Asset Allocation ─────────────────────────────────────────────────────────

@router.get("/macro/allocation")
async def get_macro_allocation():
    cached = market_cache.get("macro_allocation")
    if cached: return cached

    from routers.macro import get_macro_overview_data
    try:
        macro_data = await get_macro_overview_data()
    except Exception:
        macro_data = {}

    indicators = {item["key"]: item for item in macro_data} if isinstance(macro_data, list) else {}

    def get_val(key):
        item = indicators.get(key, {})
        return item.get("value"), item.get("prev")

    gdp_val, gdp_prev = get_val("GDP")
    cpi_val, cpi_prev = get_val("CPI")
    vix_val, _ = get_val("VIX")
    recession_prob = 0

    growth_score = 0
    if gdp_val is not None:
        if gdp_val > 2.5: growth_score += 2
        elif gdp_val > 1.0: growth_score += 1
        if gdp_prev and gdp_val > gdp_prev: growth_score += 1

    inflation_score = 0
    if cpi_val is not None:
        if cpi_val > 4: inflation_score += 2
        elif cpi_val > 2.5: inflation_score += 1
        if cpi_prev and cpi_val > cpi_prev: inflation_score += 1

    if growth_score >= 2 and inflation_score <= 1:
        quadrant = "Goldilocks"
        base_alloc = {"equities": "超配", "bonds": "標配", "commodities": "低配", "cash": "低配"}
    elif growth_score >= 2 and inflation_score >= 2:
        quadrant = "Overheating"
        base_alloc = {"equities": "標配", "bonds": "低配", "commodities": "超配", "cash": "低配"}
    elif growth_score <= 1 and inflation_score >= 2:
        quadrant = "Stagflation"
        base_alloc = {"equities": "低配", "bonds": "低配", "commodities": "超配", "cash": "超配"}
    else:
        quadrant = "Recession"
        base_alloc = {"equities": "低配", "bonds": "超配", "commodities": "低配", "cash": "超配"}

    signals = []
    if vix_val and vix_val > 25:
        signals.append({"indicator": "VIX", "value": vix_val, "signal": "避險需求上升，建議降低股票敞口"})
    if cpi_val and cpi_val > 4:
        signals.append({"indicator": "CPI", "value": cpi_val, "signal": "通膨偏高，商品和抗通膨資產具防禦價值"})

    result = {
        "quadrant": quadrant,
        "base_allocation": base_alloc,
        "adjustment_signals": signals,
        "growth_score": growth_score,
        "inflation_score": inflation_score
    }
    market_cache.set("macro_allocation", result, ttl=3600)
    return result


# ── Event Shock ──────────────────────────────────────────────────────────────

class EventShockRequest(BaseModel):
    news_text: str

@router.post("/macro/event-shock")
async def analyze_event_shock(req: EventShockRequest):
    import math, json as _json
    from utils.ai_helpers import ask_ai

    HALF_LIFE = {"geopolitical": 21, "supply": 30, "monetary": 7, "trade": 14}

    prompt = f"""你是地緣政治與總體經濟分析師。根據以下新聞內容，完成 JSON 分析，只回傳 JSON，不要有其他文字。

新聞：{req.news_text}

回傳格式（嚴格 JSON）：
{{
  "domains": {{
    "geopolitical": 0到5的整數,
    "supply": 0到5的整數,
    "monetary": 0到5的整數,
    "trade": 0到5的整數
  }},
  "severity": 1到5的整數,
  "title": "20字以內事件摘要",
  "impact": {{
    "equity": -5到5的數字,
    "oil": -5到5的數字,
    "dollar": -5到5的數字,
    "gold": -5到5的數字,
    "rates": -5到5的數字
  }},
  "reasoning": "60字以內說明衝擊邏輯"
}}

domains評分規則（請積極評估傳導鏈，不要輕易給0）：
- geopolitical: 軍事衝突、制裁、外交危機
- supply: 能源/原物料/晶片/港口供應中斷（地緣衝突若影響油氣供給此項給2-4分）
- monetary: 央行政策意外、通膨壓力導致政策轉向（油價大漲引發通膨預期時給1-2分）
- trade: 關稅、貿易禁令、出口管制
真正完全無關才給0。"""

    try:
        raw = ask_ai(prompt)
        raw = raw.strip()
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        result = _json.loads(raw.strip())
    except Exception as e:
        return {"error": f"AI解析失敗: {str(e)}"}

    domains = result.get("domains", {})
    active = {k: v for k, v in domains.items() if v > 0}
    if active:
        weighted_sum = sum(HALF_LIFE.get(k, 14) * v for k, v in active.items())
        total_score = sum(active.values())
        half_life_days = round(weighted_sum / total_score, 1)
    else:
        half_life_days = 14

    vals = list(result.get("impact", {}).values())
    shock_score = round(math.sqrt(sum(v**2 for v in vals)), 1) if vals else 0

    return {
        "domains": domains,
        "severity": result.get("severity", 1),
        "title": result.get("title", ""),
        "impact": result.get("impact", {}),
        "shock_score": shock_score,
        "half_life_days": half_life_days,
        "reasoning": result.get("reasoning", "")
    }


# ── Event Scenario Engine ────────────────────────────────────────────────────

# Chinese asset name → ASSET_MATRIX id
_ASSET_NAME_MAP = {
    "美股大盤": "sp500",   "科技成長": "tech",      "科技/成長": "tech",
    "小型股":   "small_cap","防禦股":   "defensive", "金融股":   "financials",
    "能源股":   "energy",   "新興市場": "em",         "美國長債": "lt_bond",
    "高收益債": "hy_bond",  "黃金":     "gold",       "大宗商品": "commodity",
    "美元指數": "usd",
}
_ASSET_LIST_STR = "美股大盤/科技成長/小型股/防禦股/金融股/能源股/新興市場/美國長債/高收益債/黃金/大宗商品/美元指數"

class EventScenarioRequest(BaseModel):
    event_text: str

@router.post("/macro/event-scenario")
async def analyze_event_scenario(req: EventScenarioRequest):
    """Event-driven scenario engine: input event → 3 scenarios × short/long-term asset impact."""
    if not req.event_text.strip():
        return {"error": "請輸入事件描述"}

    # ── Pull current baseline from cache ──────────────────────────────────────
    baseline = market_cache.get("hf_analysis_v4")
    macro_ctx = "（基準數據暫無，純事件推演）"
    baseline_scores: dict = {}
    asset_meta: dict = {}
    if baseline:
        l2 = baseline.get("layer2", {})
        l3 = baseline.get("layer3", {})
        regimes_now = "、".join(r["name"] for r in l3.get("regimes", [])[:2])
        macro_ctx = (
            f"當前宏觀背景：政策環境 {l2.get('policy_env','')}，"
            f"Fed {l2.get('fed_stance','')}，"
            f"殖利率曲線 {l2.get('yield_curve',0)}%，"
            f"AI行情判定：{regimes_now}"
        )
        if baseline.get("layer5"):
            for a in baseline["layer5"]["asset_outlook"]:
                baseline_scores[a["id"]] = a["score"]
                asset_meta[a["id"]] = {"name": a["name"], "color": a["color"]}

    # ── AI Scenario Generation ─────────────────────────────────────────────────
    prompt = f"""你是宏觀地緣策略師。分析以下事件，生成3個情境的資產影響評估。

事件：{req.event_text}
{macro_ctx}

嚴格以JSON格式輸出，不要任何其他文字：
{{
  "event_title": "事件標題（15字以內）",
  "scenarios": [
    {{
      "id": "base",
      "label": "基本情境",
      "probability": 55,
      "title": "情境標題（8字以內）",
      "description": "55字以內：說明此情境下的主要傳導機制和市場影響",
      "watch": "最關鍵的觀察指標或事件（15字以內）",
      "short_impacts": [
        {{"asset": "資產名（從{_ASSET_LIST_STR}選）", "delta": -2到2的整數, "reason": "8字以內原因"}}
      ],
      "long_impacts": [
        {{"asset": "資產名", "delta": -2到2的整數, "reason": "8字以內原因"}}
      ]
    }},
    {{
      "id": "escalation", "label": "升級惡化", "probability": 30,
      "title": "...", "description": "...", "watch": "...",
      "short_impacts": [...], "long_impacts": [...]
    }},
    {{
      "id": "resolution", "label": "快速緩解", "probability": 15,
      "title": "...", "description": "...", "watch": "...",
      "short_impacts": [...], "long_impacts": [...]
    }}
  ]
}}

規則：short_impacts列出5-6個最受影響的資產，long_impacts列出3-4個，三個情境probability加總必須等於100。"""

    try:
        raw = ask_ai(prompt, "宏觀地緣策略師，只輸出JSON")
        raw = raw.strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```[a-z]*\n?", "", raw)
            raw = re.sub(r"\n?```$", "", raw.strip())
        json_match = re.search(r'\{.*\}', raw, re.DOTALL)
        ai_result = json.loads(json_match.group()) if json_match else {}
    except Exception as e:
        return {"error": f"AI解析失敗: {str(e)}"}

    if not ai_result.get("scenarios"):
        return {"error": "AI未能生成情境，請重試"}

    # ── Blend event delta with baseline L5 scores ─────────────────────────────
    for scenario in ai_result["scenarios"]:
        for time_key in ("short_impacts", "long_impacts"):
            impacts = scenario.get(time_key, [])
            for item in impacts:
                aname  = item.get("asset", "")
                aid    = _ASSET_NAME_MAP.get(aname, aname)
                delta  = int(item.get("delta", 0))
                base   = baseline_scores.get(aid, 0)
                # Event weight: short-term stronger (0.8), long-term moderate (0.5)
                weight = 0.8 if time_key == "short_impacts" else 0.5
                final  = round(max(-2.0, min(2.0, base + delta * weight)), 1)
                item["asset_id"]   = aid
                item["base_score"] = round(base, 1)
                item["final"]      = final
                item["color"]      = asset_meta.get(aid, {}).get("color", "#888")

    ai_result["baseline_available"] = bool(baseline_scores)
    return ai_result


# ── Macro HF Analysis ────────────────────────────────────────────────────────

def _direction(cur, prev):
    """Return ↑ ↓ → based on relative change."""
    if prev == 0:
        return "→"
    chg = (cur - prev) / abs(prev)
    if chg > 0.005:
        return "↑"
    if chg < -0.005:
        return "↓"
    return "→"

def _matrix_score(key, val):
    """Score 0-10 for growth/inflation matrix axes using absolute thresholds."""
    if key == "GDP":
        if val >= 3: return 8.5
        if val >= 2: return 7.0
        if val >= 1: return 5.0
        if val >= 0: return 3.0
        return 1.0
    if key == "Unemployment Rate":  # inverted
        if val <= 3.5: return 9.0
        if val <= 4.0: return 7.5
        if val <= 4.5: return 6.0
        if val <= 5.0: return 4.0
        return 2.0
    if key in ("CPI", "Core PCE"):
        if val <= 1.5: return 1.5
        if val <= 2.0: return 3.0
        if val <= 2.5: return 5.0
        if val <= 3.0: return 6.5
        if val <= 4.0: return 8.0
        return 9.5
    return 5.0

def _build_layer1(macro_data):
    """Assign dimension and direction to each indicator."""
    DIM_MAP = {
        "GDP":                ("growth",    False),
        "Retail Sales":       ("growth",    False),
        "Jobless Claims":     ("growth",    True),   # inverted: ↑ bad for growth
        "Unemployment Rate":  ("growth",    True),
        "CPI":                ("inflation", False),
        "Core PCE":           ("inflation", False),
        "Fed Funds Rate":     ("policy",    False),
        "Yield Curve (10Y-2Y)":("policy",   False),
        "HY Spread":          ("risk",      True),   # inverted: ↑ = more risk
        "VIX":                ("risk",      True),
        "M2 Growth":          ("liquidity", False),
        "USD Index":          ("liquidity", True),
        "S&P 500":            ("risk",      False),
    }
    indicators = []
    dim_signals = {"growth": [], "inflation": [], "policy": [], "risk": [], "liquidity": []}

    for d in macro_data:
        k = d["key"]
        v, p = d["value"], d.get("prev", d["value"])
        raw_dir = _direction(v, p)
        dim, inverted = DIM_MAP.get(k, ("other", False))
        # For inverted indicators, flip signal meaning
        effective_dir = {"↑": "↓", "↓": "↑", "→": "→"}[raw_dir] if inverted else raw_dir
        indicators.append({
            "key": k, "value": round(v, 2), "prev": round(p, 2),
            "unit": d.get("unit", ""), "direction": raw_dir,
            "effective_dir": effective_dir, "dimension": dim
        })
        if dim in dim_signals:
            dim_signals[dim].append(effective_dir)

    def _score(signals):
        up = signals.count("↑"); dn = signals.count("↓"); tot = len(signals) or 1
        return round((up / tot) * 10, 1)

    DIM_LABELS = {
        "growth":    {10: "強勁擴張", 7: "溫和成長", 5: "中性", 3: "放緩", 0: "衰退風險"},
        "inflation": {10: "嚴重過熱", 7: "通膨偏高", 5: "溫和通膨", 3: "通膨回落", 0: "通縮風險"},
        "policy":    {10: "極度寬鬆", 7: "寬鬆偏向", 5: "中性觀望", 3: "緊縮傾向", 0: "極度緊縮"},
        "risk":      {10: "極低風險", 7: "低風險", 5: "中性", 3: "風險偏高", 0: "高風險"},
        "liquidity": {10: "流動性充裕", 7: "寬鬆流動性", 5: "中性", 3: "偏緊", 0: "流動性緊縮"},
    }
    def _label(dim, score):
        for threshold, lbl in sorted(DIM_LABELS[dim].items(), reverse=True):
            if score >= threshold:
                return lbl
        return "未知"

    dimensions = {}
    for dim, signals in dim_signals.items():
        if not signals:
            continue
        score = _score(signals)
        dominant = max(set(signals), key=signals.count) if signals else "→"
        dimensions[dim] = {"score": score, "direction": dominant, "label": _label(dim, score)}

    # ── Matrix positions (absolute level scoring for Growth × Inflation) ──
    MATRIX_KEYS = {
        "growth":    ["GDP", "Unemployment Rate"],
        "inflation": ["CPI", "Core PCE"],
    }
    def _axis(keys, macro):
        m = {d["key"]: d for d in macro}
        scores_cur, scores_prev = [], []
        for k in keys:
            if k in m:
                scores_cur.append(_matrix_score(k, m[k]["value"]))
                scores_prev.append(_matrix_score(k, m[k].get("prev", m[k]["value"])))
        if not scores_cur:
            return 5.0, 5.0
        return round(sum(scores_cur)/len(scores_cur), 1), round(sum(scores_prev)/len(scores_prev), 1)

    g_cur, g_prev = _axis(MATRIX_KEYS["growth"], macro_data)
    i_cur, i_prev = _axis(MATRIX_KEYS["inflation"], macro_data)
    matrix = {
        "current": {"growth": g_cur, "inflation": i_cur},
        "prev":    {"growth": g_prev, "inflation": i_prev},
    }

    return indicators, dimensions, matrix

def _build_layer2(macro_data):
    """Derive policy environment from Fed Rate + Yield Curve."""
    m = {d["key"]: d for d in macro_data}
    fed = m.get("Fed Funds Rate", {})
    yc  = m.get("Yield Curve (10Y-2Y)", {})
    fed_val  = fed.get("value", 0)
    fed_prev = fed.get("prev", fed_val)
    yc_val   = yc.get("value", 0)

    fed_dir = _direction(fed_val, fed_prev)
    if fed_dir == "↓":
        fed_stance = "鴿派寬鬆（降息中）"
    elif fed_dir == "↑":
        fed_stance = "鷹派緊縮（升息中）"
    else:
        fed_stance = "中性觀望（暫停期）"

    if yc_val > 1.0:
        yc_label = "正斜率（景氣樂觀）"
    elif yc_val > 0:
        yc_label = "輕微正斜率"
    elif yc_val > -0.5:
        yc_label = "趨平（衰退預警）"
    else:
        yc_label = "倒掛（強烈衰退信號）"

    # Policy quadrant: Fed direction × Yield Curve
    if fed_dir == "↓" and yc_val > 0:
        policy_env = "寬鬆期（降息+正斜率）"
    elif fed_dir == "↑" and yc_val < 0:
        policy_env = "滯脹風險（升息+倒掛）"
    elif fed_dir == "↑":
        policy_env = "緊縮期（升息進行中）"
    elif fed_dir == "↓" and yc_val < 0:
        policy_env = "危機應對（降息+倒掛）"
    else:
        policy_env = "中性觀望"

    return {
        "fed_rate": round(fed_val, 2),
        "fed_direction": fed_dir,
        "fed_stance": fed_stance,
        "yield_curve": round(yc_val, 2),
        "yield_curve_label": yc_label,
        "policy_env": policy_env,
    }

# ---------------------------------------------------------------------------
# Layer 4: Transmission Chain Knowledge Base
# ---------------------------------------------------------------------------

CHAIN_LIBRARY = [
    # ── 貨幣政策傳導 ──────────────────────────────────────────────────────
    {
        "id": "mon_1", "category": "貨幣政策", "color": "#3b82f6",
        "name": "升息緊縮鏈",
        "steps": ["Fed 升息", "實質利率↑", "折現率↑", "成長股估值壓縮"],
        "assets": {
            "科技股": {"dir": "↓↓", "lag": "即時"},
            "美股": {"dir": "↓", "lag": "1-3月"},
            "美債": {"dir": "↓", "lag": "即時"},
            "黃金": {"dir": "↓", "lag": "1月"},
            "美元": {"dir": "↑", "lag": "即時"},
        },
        "strength": 5,
        "desc": "升息直接拉高折現率，高本益比成長股首當其衝，債券同步受壓。",
        "triggers": ["升息", "緊縮", "鷹派"],
    },
    {
        "id": "mon_2", "category": "貨幣政策", "color": "#3b82f6",
        "name": "降息刺激鏈",
        "steps": ["Fed 降息", "實質利率↓", "流動性充裕", "風險資產上漲"],
        "assets": {
            "科技股": {"dir": "↑↑", "lag": "即時"},
            "美股": {"dir": "↑", "lag": "1月"},
            "美債": {"dir": "↑", "lag": "即時"},
            "黃金": {"dir": "↑", "lag": "1-2月"},
            "美元": {"dir": "↓", "lag": "1月"},
        },
        "strength": 5,
        "desc": "降息釋放流動性，壓縮無風險利率，推動估值擴張與資產重估。",
        "triggers": ["降息", "寬鬆", "鴿派"],
    },
    {
        "id": "mon_3", "category": "貨幣政策", "color": "#3b82f6",
        "name": "殖利率倒掛傳導鏈",
        "steps": ["10Y-2Y倒掛", "銀行息差壓縮", "信貸收緊", "衰退機率升溫"],
        "assets": {
            "金融股": {"dir": "↓↓", "lag": "即時"},
            "美股": {"dir": "↓", "lag": "6-12月"},
            "長債": {"dir": "↑", "lag": "即時"},
            "黃金": {"dir": "↑", "lag": "3月"},
            "美元": {"dir": "↑", "lag": "短期"},
        },
        "strength": 4,
        "desc": "殖利率倒掛壓縮銀行利差，歷史上為衰退領先指標，需關注後續信貸收縮。",
        "triggers": ["倒掛", "衰退", "緊縮"],
    },
    # ── 通膨壓力傳導 ──────────────────────────────────────────────────────
    {
        "id": "inf_1", "category": "通膨壓力", "color": "#ef4444",
        "name": "通膨加速緊縮鏈",
        "steps": ["CPI/PCE↑", "Fed 被迫鷹派", "實質購買力↓", "消費類股承壓"],
        "assets": {
            "消費股": {"dir": "↓", "lag": "1-3月"},
            "美債": {"dir": "↓↓", "lag": "即時"},
            "能源股": {"dir": "↑", "lag": "即時"},
            "TIPS": {"dir": "↑", "lag": "即時"},
            "黃金": {"dir": "→", "lag": "混合"},
        },
        "strength": 4,
        "desc": "通膨上升迫使 Fed 鷹派應對，消費需求受壓，能源/大宗商品相對受益。",
        "triggers": ["通膨", "CPI", "滯脹", "升息"],
    },
    {
        "id": "inf_2", "category": "通膨壓力", "color": "#ef4444",
        "name": "滯脹傳導鏈",
        "steps": ["增長↓ + 通膨↑", "Fed 政策兩難", "實質利率不確定", "資產定價混亂"],
        "assets": {
            "美股": {"dir": "↓↓", "lag": "即時"},
            "長債": {"dir": "↓↓", "lag": "即時"},
            "黃金": {"dir": "↑↑", "lag": "即時"},
            "大宗商品": {"dir": "↑", "lag": "短期"},
            "現金": {"dir": "↑", "lag": "即時"},
        },
        "strength": 5,
        "desc": "滯脹是最惡劣的宏觀組合，股債雙殺，黃金與大宗商品為最佳避風港。",
        "triggers": ["滯脹", "衰退", "通膨"],
    },
    {
        "id": "inf_3", "category": "通膨壓力", "color": "#ef4444",
        "name": "通膨見頂反轉鏈",
        "steps": ["CPI 拐點出現", "降息預期升溫", "債券反彈", "成長股估值修復"],
        "assets": {
            "科技股": {"dir": "↑↑", "lag": "預期驅動"},
            "長債": {"dir": "↑↑", "lag": "即時"},
            "黃金": {"dir": "↑", "lag": "1月"},
            "美元": {"dir": "↓", "lag": "1-2月"},
            "金融股": {"dir": "↓", "lag": "1月"},
        },
        "strength": 4,
        "desc": "通膨見頂是行情轉折點，市場搶先反映降息預期，成長股與長債率先受益。",
        "triggers": ["通膨下降", "降息", "軟著陸"],
    },
    # ── 經濟周期傳導 ──────────────────────────────────────────────────────
    {
        "id": "cyc_1", "category": "經濟周期", "color": "#22c55e",
        "name": "景氣復甦輪動鏈",
        "steps": ["增長↑", "企業盈利↑", "就業改善", "消費與資本支出擴張"],
        "assets": {
            "順周期股": {"dir": "↑↑", "lag": "即時"},
            "小型股": {"dir": "↑↑", "lag": "1-2月"},
            "工業股": {"dir": "↑", "lag": "1月"},
            "長債": {"dir": "↓", "lag": "3月"},
            "防禦股": {"dir": "↓", "lag": "相對落後"},
        },
        "strength": 4,
        "desc": "復甦初期順周期資產率先表現，小型股與工業股受益最深，防禦股相對落後。",
        "triggers": ["復甦", "增長", "軟著陸", "擴張"],
    },
    {
        "id": "cyc_2", "category": "經濟周期", "color": "#22c55e",
        "name": "衰退避險鏈",
        "steps": ["GDP 下滑", "失業率↑", "消費萎縮", "資金轉向防禦"],
        "assets": {
            "防禦股": {"dir": "↑", "lag": "即時"},
            "長債": {"dir": "↑↑", "lag": "即時"},
            "黃金": {"dir": "↑", "lag": "1月"},
            "工業股": {"dir": "↓↓", "lag": "即時"},
            "能源": {"dir": "↓", "lag": "3月"},
        },
        "strength": 5,
        "desc": "衰退期資金系統性轉向避險，防禦股與長債為核心配置，周期股與能源承壓。",
        "triggers": ["衰退", "增長↓", "硬著陸", "失業"],
    },
    {
        "id": "cyc_3", "category": "經濟周期", "color": "#22c55e",
        "name": "過熱週期轉折鏈",
        "steps": ["經濟過熱", "通膨↑ + 供給瓶頸", "Fed 超預期緊縮", "周期頂部反轉"],
        "assets": {
            "大宗商品": {"dir": "↑→↓", "lag": "短多長空"},
            "能源股": {"dir": "↑→↓", "lag": "短多"},
            "科技股": {"dir": "↓", "lag": "即時"},
            "美股": {"dir": "↓", "lag": "6月"},
            "現金": {"dir": "↑", "lag": "漸進"},
        },
        "strength": 3,
        "desc": "過熱週期末段資產表現分化，能源短多但需警惕 Fed 超預期收緊引發頂部反轉。",
        "triggers": ["過熱", "通膨上升", "升息"],
    },
    # ── 流動性信貸傳導 ────────────────────────────────────────────────────
    {
        "id": "liq_1", "category": "流動性信貸", "color": "#a78bfa",
        "name": "流動性寬鬆擴張鏈",
        "steps": ["M2 增加", "信貸寬鬆", "槓桿↑", "風險資產全面上漲"],
        "assets": {
            "美股": {"dir": "↑↑", "lag": "即時"},
            "加密貨幣": {"dir": "↑↑", "lag": "領先"},
            "高收益債": {"dir": "↑", "lag": "1月"},
            "新興市場": {"dir": "↑", "lag": "1-3月"},
            "美元": {"dir": "↓", "lag": "1月"},
        },
        "strength": 4,
        "desc": "M2 擴張驅動全面風險偏好，高Beta資產與新興市場最為受益。",
        "triggers": ["流動性", "寬鬆", "M2", "降息"],
    },
    {
        "id": "liq_2", "category": "流動性信貸", "color": "#a78bfa",
        "name": "信用緊縮傳導鏈",
        "steps": ["HY 利差擴大", "企業融資困難", "資本支出↓", "盈利預期下修"],
        "assets": {
            "高收益債": {"dir": "↓↓", "lag": "即時"},
            "小型股": {"dir": "↓↓", "lag": "1月"},
            "金融股": {"dir": "↓", "lag": "1月"},
            "投資級債": {"dir": "→", "lag": "分化"},
            "長債": {"dir": "↑", "lag": "避險需求"},
        },
        "strength": 4,
        "desc": "高收益利差是信用風險的晴雨表，擴大時高槓桿小型股與垃圾債首先受壓。",
        "triggers": ["信用", "緊縮", "衰退", "倒掛"],
    },
    # ── 風險情緒傳導 ──────────────────────────────────────────────────────
    {
        "id": "rsk_1", "category": "風險情緒", "color": "#f59e0b",
        "name": "Risk-On 行情鏈",
        "steps": ["政策確定性↑", "VIX↓", "資金入市", "高Beta股領漲"],
        "assets": {
            "科技股": {"dir": "↑↑", "lag": "即時"},
            "小型股": {"dir": "↑↑", "lag": "即時"},
            "新興市場": {"dir": "↑", "lag": "1月"},
            "黃金": {"dir": "↓", "lag": "相對落後"},
            "美債": {"dir": "↓", "lag": "資金轉出"},
        },
        "strength": 3,
        "desc": "市場情緒改善推動資金從避險轉向進攻，高 Beta 資產與科技股領漲。",
        "triggers": ["Risk-on", "復甦", "軟著陸", "降息"],
    },
    {
        "id": "rsk_2", "category": "風險情緒", "color": "#f59e0b",
        "name": "Risk-Off 避險鏈",
        "steps": ["不確定性事件", "VIX 飆升", "強制去槓桿", "避險資產湧入"],
        "assets": {
            "黃金": {"dir": "↑↑", "lag": "即時"},
            "美債": {"dir": "↑↑", "lag": "即時"},
            "美元": {"dir": "↑", "lag": "即時"},
            "美股": {"dir": "↓↓", "lag": "即時"},
            "新興市場": {"dir": "↓↓", "lag": "即時"},
        },
        "strength": 5,
        "desc": "恐慌情緒觸發流動性溢價，黃金、美債、美元三角避險齊漲，新興市場資金外逃。",
        "triggers": ["Risk-off", "衰退", "恐慌", "危機", "避險"],
    },
    # ── 跨資產傳導 ────────────────────────────────────────────────────────
    {
        "id": "xas_1", "category": "跨資產", "color": "#38bdf8",
        "name": "油價通膨傳導鏈",
        "steps": ["油價↑", "能源通膨輸入", "CPI↑", "Fed 鷹派↑"],
        "assets": {
            "能源股": {"dir": "↑↑", "lag": "即時"},
            "航空/運輸": {"dir": "↓", "lag": "1-3月"},
            "長債": {"dir": "↓", "lag": "1月"},
            "TIPS": {"dir": "↑", "lag": "即時"},
            "消費股": {"dir": "↓", "lag": "2-3月"},
        },
        "strength": 3,
        "desc": "油價是通膨的重要輸入源，持續高油價迫使 Fed 維持鷹派，傳導至終端消費。",
        "triggers": ["通膨", "能源", "油價", "過熱"],
    },
    {
        "id": "xas_2", "category": "跨資產", "color": "#38bdf8",
        "name": "美元強勢傳導鏈",
        "steps": ["美元↑", "新興市場資本外流", "美股外銷盈利↓", "大宗商品承壓"],
        "assets": {
            "新興市場": {"dir": "↓↓", "lag": "即時"},
            "大宗商品": {"dir": "↓", "lag": "1月"},
            "跨國企業": {"dir": "↓", "lag": "財報季"},
            "美元資產": {"dir": "↑", "lag": "即時"},
            "黃金": {"dir": "↓", "lag": "1月"},
        },
        "strength": 3,
        "desc": "強美元是新興市場的緊縮閥，同時壓制以美元計價的大宗商品與跨國企業盈利。",
        "triggers": ["美元", "升息", "緊縮", "Risk-off"],
    },
    {
        "id": "xas_3", "category": "跨資產", "color": "#38bdf8",
        "name": "AI 科技行情鏈",
        "steps": ["AI 資本支出↑", "算力需求暴增", "半導體/雲端受益", "科技股溢價擴張"],
        "assets": {
            "半導體": {"dir": "↑↑", "lag": "即時"},
            "科技股": {"dir": "↑↑", "lag": "即時"},
            "電力/核能": {"dir": "↑", "lag": "1-3月"},
            "價值股": {"dir": "↓", "lag": "相對落後"},
            "小型股": {"dir": "→", "lag": "分化"},
        },
        "strength": 4,
        "desc": "AI 資本支出周期驅動半導體與雲端基礎設施需求，電力能源需求亦同步放大。",
        "triggers": ["AI", "科技", "半導體", "成長"],
    },
]

def _build_layer4(layer2: dict, layer3: dict, layer1_dimensions: dict) -> dict:
    """Select top transmission chains based on L2 policy + L3 regimes + L1 dimensions."""
    fed_stance  = layer2.get("fed_stance", "")
    policy_env  = layer2.get("policy_env", "")
    yield_curve = layer2.get("yield_curve", 0)
    regimes = layer3.get("regimes", [])
    regime_text = " ".join(r.get("name","") + " " + r.get("category","") for r in regimes)
    growth_dir   = layer1_dimensions.get("growth",   {}).get("direction", "→")
    inflation_dir= layer1_dimensions.get("inflation",{}).get("direction", "→")

    # Build combined context string for keyword matching
    context = f"{fed_stance} {policy_env} {regime_text} {growth_dir} {inflation_dir}"
    if yield_curve < -0.1:
        context += " 倒掛"

    def score_chain(chain):
        s = 0
        for kw in chain["triggers"]:
            if kw in context:
                s += 2
        # Directional bonus
        if growth_dir == "↓" and chain["id"] in ("cyc_2","liq_2","rsk_2","mon_3"):
            s += 3
        if growth_dir == "↑" and chain["id"] in ("cyc_1","rsk_1","liq_1","mon_2"):
            s += 3
        if inflation_dir == "↑" and chain["id"] in ("inf_1","inf_2","xas_1","mon_1"):
            s += 3
        if inflation_dir == "↓" and chain["id"] in ("inf_3","mon_2","rsk_1"):
            s += 3
        return s

    scored = sorted(CHAIN_LIBRARY, key=score_chain, reverse=True)
    selected = scored[:5]

    return {
        "chains": selected,
        "total": len(CHAIN_LIBRARY),
        "context_summary": f"基於{policy_env}環境，結合{', '.join(r['name'] for r in regimes[:2])}行情",
    }


# ---------------------------------------------------------------------------
# Layer 5: Asset Impact Matrix
# ---------------------------------------------------------------------------

ASSET_MATRIX = {
    "regimes": [
        {"id": "mon_ease",      "name": "降息/寬鬆",  "color": "#3b82f6"},
        {"id": "mon_tighten",   "name": "升息/緊縮",  "color": "#ef4444"},
        {"id": "cyc_recovery",  "name": "復甦/擴張",  "color": "#22c55e"},
        {"id": "cyc_recession", "name": "衰退/硬著陸","color": "#f97316"},
        {"id": "inf_rising",    "name": "通膨上升",   "color": "#facc15"},
        {"id": "stagflation",   "name": "滯脹",       "color": "#dc2626"},
        {"id": "risk_on",       "name": "Risk-On",    "color": "#a78bfa"},
        {"id": "risk_off",      "name": "Risk-Off",   "color": "#94a3b8"},
        {"id": "ai_tech",       "name": "AI科技",     "color": "#38bdf8"},
    ],
    "assets": [
        {"id": "sp500",     "name": "美股大盤",  "color": "#60a5fa",
         "scores": {"mon_ease":2,"mon_tighten":-1,"cyc_recovery":2,"cyc_recession":-2,"inf_rising":-1,"stagflation":-2,"risk_on":2,"risk_off":-2,"ai_tech":1}},
        {"id": "tech",      "name": "科技/成長", "color": "#a78bfa",
         "scores": {"mon_ease":2,"mon_tighten":-2,"cyc_recovery":1,"cyc_recession":-2,"inf_rising":-2,"stagflation":-2,"risk_on":2,"risk_off":-2,"ai_tech":2}},
        {"id": "small_cap", "name": "小型股",    "color": "#34d399",
         "scores": {"mon_ease":2,"mon_tighten":-1,"cyc_recovery":2,"cyc_recession":-2,"inf_rising":-1,"stagflation":-2,"risk_on":2,"risk_off":-2,"ai_tech":0}},
        {"id": "defensive", "name": "防禦股",    "color": "#86efac",
         "scores": {"mon_ease":0,"mon_tighten":1,"cyc_recovery":-1,"cyc_recession":1,"inf_rising":0,"stagflation":0,"risk_on":-1,"risk_off":2,"ai_tech":-1}},
        {"id": "financials","name": "金融股",    "color": "#fb923c",
         "scores": {"mon_ease":1,"mon_tighten":1,"cyc_recovery":2,"cyc_recession":-2,"inf_rising":0,"stagflation":-1,"risk_on":1,"risk_off":-2,"ai_tech":0}},
        {"id": "energy",    "name": "能源股",    "color": "#facc15",
         "scores": {"mon_ease":0,"mon_tighten":0,"cyc_recovery":1,"cyc_recession":-1,"inf_rising":2,"stagflation":1,"risk_on":1,"risk_off":-1,"ai_tech":0}},
        {"id": "em",        "name": "新興市場",  "color": "#f87171",
         "scores": {"mon_ease":2,"mon_tighten":-2,"cyc_recovery":1,"cyc_recession":-2,"inf_rising":-1,"stagflation":-2,"risk_on":2,"risk_off":-2,"ai_tech":0}},
        {"id": "lt_bond",   "name": "美國長債",  "color": "#38bdf8",
         "scores": {"mon_ease":2,"mon_tighten":-2,"cyc_recovery":-1,"cyc_recession":2,"inf_rising":-2,"stagflation":-2,"risk_on":-1,"risk_off":2,"ai_tech":-1}},
        {"id": "hy_bond",   "name": "高收益債",  "color": "#c084fc",
         "scores": {"mon_ease":2,"mon_tighten":-1,"cyc_recovery":1,"cyc_recession":-2,"inf_rising":0,"stagflation":-2,"risk_on":2,"risk_off":-2,"ai_tech":1}},
        {"id": "gold",      "name": "黃金",      "color": "#fbbf24",
         "scores": {"mon_ease":1,"mon_tighten":-1,"cyc_recovery":0,"cyc_recession":1,"inf_rising":1,"stagflation":2,"risk_on":0,"risk_off":2,"ai_tech":0}},
        {"id": "commodity", "name": "大宗商品",  "color": "#a3e635",
         "scores": {"mon_ease":1,"mon_tighten":0,"cyc_recovery":1,"cyc_recession":-1,"inf_rising":2,"stagflation":1,"risk_on":1,"risk_off":-1,"ai_tech":0}},
        {"id": "usd",       "name": "美元指數",  "color": "#94a3b8",
         "scores": {"mon_ease":-1,"mon_tighten":2,"cyc_recovery":0,"cyc_recession":1,"inf_rising":1,"stagflation":0,"risk_on":-1,"risk_off":2,"ai_tech":0}},
    ],
}

# Map L3 regime names → ASSET_MATRIX regime IDs
L3_TO_MATRIX = {
    "降息牛市": "mon_ease", "寬鬆流動性牛市": "mon_ease",
    "降息衰退行情": "mon_ease", "流動性氾濫行情": "mon_ease",
    "升息熊市": "mon_tighten", "緊縮流動性熊市": "mon_tighten",
    "流動性收縮行情": "mon_tighten", "信用緊縮行情": "mon_tighten",
    "經濟復甦行情": "cyc_recovery", "軟著陸行情": "cyc_recovery",
    "成長股行情": "cyc_recovery", "經濟過熱行情": "cyc_recovery",
    "通膨下降行情": "cyc_recovery", "價值股行情": "cyc_recovery",
    "經濟衰退行情": "cyc_recession", "硬著陸行情": "cyc_recession",
    "銀行危機行情": "risk_off",
    "通膨上升行情": "inf_rising", "成長+通膨同步行情": "inf_rising",
    "滯脹行情": "stagflation",
    "Risk-on行情": "risk_on", "投機泡沫行情": "risk_on", "小型股行情": "risk_on",
    "Risk-off行情": "risk_off", "恐慌拋售行情": "risk_off",
    "避險資產行情": "risk_off", "防禦股行情": "risk_off",
    "AI科技行情": "ai_tech", "半導體周期行情": "ai_tech",
    "科技股行情": "ai_tech", "新能源行情": "ai_tech",
}


def _build_layer5(layer3: dict, layer2: dict) -> dict:
    """Build asset impact matrix with current regime weighting from L3."""
    regimes_l3 = layer3.get("regimes", [])

    # Accumulate weights from L3 regime names → matrix IDs
    raw_weights: dict = {}
    total_conf = 0
    for r in regimes_l3:
        name = r.get("name", "")
        conf = float(r.get("confidence", 50))
        mid = L3_TO_MATRIX.get(name)
        if mid:
            raw_weights[mid] = raw_weights.get(mid, 0) + conf
            total_conf += conf

    # Normalize
    if total_conf > 0:
        weights = {k: round(v / total_conf, 3) for k, v in raw_weights.items()}
    else:
        # Fallback: derive from L2 policy env
        policy_env = layer2.get("policy_env", "")
        fed_dir = layer2.get("fed_direction", "→")
        yc = layer2.get("yield_curve", 0)
        if "降息" in policy_env or fed_dir == "↓":
            weights = {"mon_ease": 1.0}
        elif "升息" in policy_env or fed_dir == "↑":
            weights = {"mon_tighten": 0.7, "risk_off": 0.3}
        elif yc < -0.3:
            weights = {"cyc_recession": 0.6, "risk_off": 0.4}
        else:
            weights = {"cyc_recovery": 0.5, "risk_on": 0.5}

    # Compute current weighted outlook score per asset
    asset_outlook = []
    for asset in ASSET_MATRIX["assets"]:
        w_score = sum(weights.get(rid, 0) * asset["scores"].get(rid, 0)
                      for rid in weights)
        w_score = round(w_score, 2)

        if w_score >= 1.5:
            signal, sig_color = "強力看多", "#22c55e"
        elif w_score >= 0.7:
            signal, sig_color = "偏多",     "#86efac"
        elif w_score >= 0.2:
            signal, sig_color = "中性偏多", "#a3e635"
        elif w_score >= -0.2:
            signal, sig_color = "中性",     "#555"
        elif w_score >= -0.7:
            signal, sig_color = "中性偏空", "#f87171"
        elif w_score >= -1.5:
            signal, sig_color = "偏空",     "#ef4444"
        else:
            signal, sig_color = "強力看空", "#dc2626"

        asset_outlook.append({
            "id": asset["id"], "name": asset["name"],
            "color": asset["color"],
            "score": w_score, "signal": signal, "signal_color": sig_color,
        })

    asset_outlook.sort(key=lambda x: x["score"], reverse=True)
    top_picks  = [a for a in asset_outlook if a["score"] >= 0.7][:4]
    avoid_list = [a for a in reversed(asset_outlook)  if a["score"] <= -0.7][:4]

    active_regimes = [
        {"id": k,
         "name": next((r["name"] for r in ASSET_MATRIX["regimes"] if r["id"] == k), k),
         "color": next((r["color"] for r in ASSET_MATRIX["regimes"] if r["id"] == k), "#888"),
         "weight": round(v * 100)}
        for k, v in sorted(weights.items(), key=lambda x: -x[1]) if v > 0.05
    ]

    return {
        "matrix":         ASSET_MATRIX,
        "weights":        weights,
        "active_regimes": active_regimes,
        "asset_outlook":  asset_outlook,
        "top_picks":      top_picks,
        "avoid_list":     avoid_list,
    }


REGIME_LIST = """
貨幣政策行情：降息牛市 / 升息熊市 / 降息衰退行情 / 寬鬆流動性牛市 / 緊縮流動性熊市
經濟周期行情：經濟復甦行情 / 經濟過熱行情 / 經濟衰退行情 / 軟著陸行情 / 硬著陸行情
通膨行情：通膨上升行情 / 通膨下降行情 / 滯脹行情 / 通縮行情 / 成長+通膨同步行情
流動性行情：流動性氾濫行情 / 流動性收縮行情 / 信用擴張行情 / 信用緊縮行情 / 銀行危機行情
風險偏好行情：Risk-on行情 / Risk-off行情 / 避險資產行情 / 投機泡沫行情 / 恐慌拋售行情
資產輪動行情：成長股行情 / 價值股行情 / 科技股行情 / 防禦股行情 / 小型股行情
商品周期行情：大宗商品牛市 / 能源行情 / 金屬行情 / 農產品行情 / 商品崩跌行情
科技主導行情：AI科技行情 / 半導體周期行情 / 新能源行情 / 生技行情 / 科技泡沫行情
"""

@router.get("/macro/hf-analysis")
async def get_hf_analysis():
    """Macro HF 5-Layer Framework: L1 indicators, L2 policy, L3 regime."""
    cached = market_cache.get("hf_analysis_v4")
    if cached:
        return cached

    macro_data = await get_macro_overview_data()
    if not macro_data:
        return {"error": "No macro data available"}

    # L1: indicator directions + dimension scores
    indicators, dimensions, matrix = _build_layer1(macro_data)

    # L2: policy environment
    layer2 = _build_layer2(macro_data)

    # L3: AI regime classification
    dim_summary = "; ".join(
        f"{k}={v['label']}({v['direction']})" for k, v in dimensions.items()
    )
    macro_str = "\n".join(
        f"- {d['key']}: {d['value']}{d['unit']}（方向{d['direction']}）" for d in indicators
    )

    regime_prompt = f"""你是宏觀對沖基金策略師。根據以下總體經濟數據，從行情模板清單中選出最符合當前市場狀態的行情（最多3個，按重要性排序）。

當前指標摘要：{dim_summary}
政策環境：{layer2['policy_env']}
詳細指標：
{macro_str}

行情模板清單：
{REGIME_LIST}

嚴格以JSON回傳，不要其他文字：
{{
  "regimes": [
    {{
      "name": "行情名稱",
      "category": "所屬大類",
      "confidence": 75,
      "reason": "因為[具體指標]，判斷為XX行情",
      "asset_impact": {{"股市": "↓ 壓力", "債券": "↑ 避險", "黃金": "→", "能源": "→", "科技": "↓"}},
      "watch": "接下來需要觀察的指標或事件"
    }}
  ],
  "summary": "綜合說明：目前市場處於XX環境，主要影響XX資產，建議關注XX（60字以內）"
}}"""

    try:
        raw = ask_ai(regime_prompt, "宏觀對沖基金策略師，只輸出JSON")
        json_match = re.search(r'\{.*\}', raw, re.DOTALL)
        layer3 = json.loads(json_match.group()) if json_match else {"regimes": [], "summary": "分析失敗"}
    except Exception:
        layer3 = {"regimes": [], "summary": "分析失敗"}

    # L4: Transmission chains
    layer4 = _build_layer4(layer2, layer3, dimensions)

    # L4 AI explanation — why these chains, key driver, what to watch
    try:
        chain_descs = "\n".join(
            f"- {c['name']}（{c['category']}）：{c['desc']}"
            for c in layer4["chains"]
        )
        dim_summary = "；".join(
            f"{k}={v['label']}"
            for k, v in dimensions.items()
            if k in ("growth", "inflation", "policy", "risk")
        )
        regimes_str = "、".join(
            f"{r['name']}({r['confidence']}%)"
            for r in layer3.get("regimes", [])[:2]
        )
        l4_prompt = f"""你是資深宏觀策略師。根據以下資訊，用繁體中文撰寫一段傳導邏輯解析。

當前選取傳導鏈：
{chain_descs}

宏觀環境：
- 政策環境：{layer2['policy_env']}（Fed：{layer2['fed_stance']}）
- 殖利率曲線：{layer2['yield_curve']}%
- 維度評估：{dim_summary}
- AI行情判定：{regimes_str}

請說明三個重點：
①這些傳導鏈被選出的原因，引用至少兩個具體指標數值
②當前最關鍵的單一驅動因素是什麼，為何它主導方向
③投資人後續需要觀察哪個數據或事件來確認或否定這個方向

語氣如彭博宏觀策略報告，不使用條列或標題，連貫論述，全文120字以內。"""
        layer4["explain"] = ask_ai(l4_prompt, "資深宏觀策略師") or ""
    except Exception:
        layer4["explain"] = ""

    # L5: Asset impact matrix
    layer5 = _build_layer5(layer3, layer2)

    result = {
        "layer1": {"indicators": indicators, "dimensions": dimensions, "matrix": matrix},
        "layer2": layer2,
        "layer3": layer3,
        "layer4": layer4,
        "layer5": layer5,
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    market_cache.set("hf_analysis_v4", result, ttl=21600)  # v4: L4 AI explain
    return result


# ---------------------------------------------------------------------------
# Buffett Indicator endpoint
# ---------------------------------------------------------------------------

import os, requests as _req

@router.get("/macro/buffett-indicator")
async def get_buffett_indicator():
    """
    Buffett Indicator = Wilshire 5000 Total Market Cap / US GDP
    Uses FRED: WILL5000PRFC (Wilshire 5000, $B) and GDP (nominal, $B, quarterly).
    Also returns S&P 500 trailing PE from yfinance for cross-reference.
    Cache 6h.
    """
    cached = market_cache.get("buffett_indicator")
    if cached:
        return cached

    FRED_KEY = os.getenv("FRED_API_KEY")
    FRED_BASE = "https://api.stlouisfed.org/fred/series/observations"

    def _fred(series: str, lookback: int = 550) -> list[tuple[str, float]]:
        if not FRED_KEY:
            return []
        start = (datetime.date.today() - datetime.timedelta(days=lookback)).strftime("%Y-%m-%d")
        params = {"series_id": series, "api_key": FRED_KEY, "file_type": "json",
                  "sort_order": "asc", "observation_start": start, "limit": 200}
        try:
            r = _req.get(FRED_BASE, params=params, timeout=15)
            r.raise_for_status()
            return [(o["date"], float(o["value"]))
                    for o in r.json().get("observations", [])
                    if o["value"] not in (".", "")]
        except Exception:
            return []

    # WILL5000INDFC = Wilshire 5000 Full Cap Index Value ($Billions), quarterly
    # Fallback: WILL5000IND (daily version, same units)
    will_pts = _fred("WILL5000INDFC", 700) or _fred("WILL5000IND", 700)
    gdp_pts  = _fred("GDP", 700)   # $B, quarterly

    # Compute indicator = will / gdp * 100 (%)
    # Align by quarter start month (YYYY-MM); GDP uses YYYY-01, YYYY-04, YYYY-07, YYYY-10
    will_map = {}
    for d, v in will_pts:
        will_map[d[:7]] = v          # keep last value per month
    gdp_map = {d[:7]: v for d, v in gdp_pts}

    # Only include months where GDP is reported (quarters)
    common = sorted(k for k in gdp_map if k in will_map)

    history = []
    for m in common[-16:]:          # last 4 years of quarters
        ratio = round(will_map[m] / gdp_map[m] * 100, 1)
        history.append({"date": m, "ratio": ratio})

    current_ratio  = history[-1]["ratio"]  if history else None
    prev_ratio     = history[-2]["ratio"]  if len(history) > 1 else None

    # Interpretation bands (Buffett himself called >100% overvalued)
    def _interp(v):
        if v is None:   return "無數據", "na"
        if v < 75:      return "顯著低估 · 買入訊號",      "safe"
        if v < 90:      return "合理估值 · 謹慎樂觀",      "safe"
        if v < 115:     return "適度高估 · 謹慎持有",      "warn"
        if v < 135:     return "明顯高估 · 降低風險敞口",  "warn"
        return              "極度高估 · 防禦配置",         "danger"

    label, level = _interp(current_ratio)

    # S&P 500 TTM PE for cross-reference
    try:
        sp_pe = yf.Ticker("SPY").info.get("trailingPE")
    except Exception:
        sp_pe = None

    # Historical context (post-1995 peaks/troughs)
    HIST_CONTEXT = [
        {"event": "2000 科技泡沫頂點", "ratio": 183},
        {"event": "2007 金融危機前夕", "ratio": 110},
        {"event": "2009 金融危機底部", "ratio":  57},
        {"event": "2020 COVID 底部",   "ratio":  77},
        {"event": "2021 疫情後高點",   "ratio": 195},
    ]

    result = {
        "updated_at":    datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "current_ratio": current_ratio,
        "prev_ratio":    prev_ratio,
        "delta":         round(current_ratio - prev_ratio, 1) if (current_ratio and prev_ratio) else None,
        "label":         label,
        "level":         level,
        "sp_pe":         round(sp_pe, 1) if sp_pe else None,
        "history":       history,
        "hist_context":  HIST_CONTEXT,
    }
    market_cache.set("buffett_indicator", result, ttl=21600)
    return result
