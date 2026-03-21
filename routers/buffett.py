import os
import json
import datetime
import pandas as pd
import yfinance as yf
from concurrent.futures import ThreadPoolExecutor, as_completed
from fastapi import APIRouter, Query, Depends, HTTPException
from sqlalchemy.orm import Session
from database import SessionLocal, Watchlist, BuffettReport
from utils.cache import SimpleCache
from utils.ai_helpers import ask_ai

router = APIRouter()
buffett_cache = SimpleCache(default_ttl=21600)  # 6 hours

# ── Preset screened lists ────────────────────────────────────────────────────
PRESET_LISTS = {
    "buffett": {
        "name": "巴菲特持股",
        "desc": "Berkshire Hathaway 13F 前40大持股",
        "symbols": [
            "AAPL","BAC","AXP","KO","CVX","OXY","KHC","MCO","CB","DVA",
            "VRSN","AMZN","COF","BK","V","MA","CHTR","GM","AON","ULTA",
            "JNJ","PG","WMT","USB","BRK.B","LSXMA","ALLY","HPQ","SNOW","LPX",
            "NVR","RH","FWONK","SIRI","DEO","ATVI","UPS","JEF","PARA","TMUS",
        ],
    },
    "dividend": {
        "name": "股息貴族",
        "desc": "連續25年以上配息增長的S&P500成分股",
        "symbols": [
            "JNJ","PG","KO","MMM","CL","GPC","ABT","ADP","AFL","APD",
            "AOS","BDX","CAT","CVX","CINF","CTAS","ECL","ED","DOV","EMR",
            "GD","GWW","HRL","ITW","IBM","KMB","LOW","MCD","MDT","MKC",
            "NEE","NUE","PEP","PNR","PPG","PH","ROP","ROST","SHW","SPGI",
            "SYY","TGT","TROW","WMT","XOM","FRT","BEN","EXPD","NVS","CLX",
        ],
    },
    "dow30": {
        "name": "道瓊30",
        "desc": "道瓊工業指數30支成分藍籌股",
        "symbols": [
            "AAPL","AMGN","AXP","BA","CAT","CRM","CSCO","CVX","DIS","DOW",
            "GS","HD","HON","IBM","INTC","JNJ","JPM","KO","MCD","MMM",
            "MRK","MSFT","NKE","PG","TRV","UNH","V","VZ","WBA","WMT",
        ],
    },
    "tech": {
        "name": "科技龍頭",
        "desc": "FAANG + 半導體 + 企業軟體核心持倉",
        "symbols": [
            "AAPL","MSFT","GOOGL","AMZN","META","NVDA","AVGO","ORCL","ADBE","CRM",
            "AMD","QCOM","TXN","AMAT","LRCX","KLAC","MU","INTC","NOW","SNOW",
        ],
    },
    "defensive": {
        "name": "防禦型精選",
        "desc": "消費必需 · 醫療 · 公用，穿越景氣循環",
        "symbols": [
            "JNJ","PG","KO","PEP","WMT","COST","MCD","MRK","ABBV","ABT",
            "UNH","CVS","LLY","AMGN","BMY","NEE","DUK","SO","D","AEP",
            "CL","KMB","GIS","K","HRL","SYY","CLX","CHD","MKC","TSN",
        ],
    },
}

# ── Sectors unsuitable for DCF ───────────────────────────────────────────────
UNSUITABLE_SECTORS = {
    "Financial Services": ("❌ 不適合", "金融股資產負債表結構特殊，建議改用 P/B 或 ROE 比較"),
    "Real Estate":        ("❌ 不適合", "REIT 以 FFO/AFFO 估值更準確，DCF 不適用"),
}

# ── Sector-specific moat dimensions ──────────────────────────────────────────
SECTOR_MOAT_DIMS = {
    "Healthcare":             [("patent","專利護城河"),("rd_scale","R&D規模"),("regulatory","監管壁壘"),("pipeline","產品管線"),("brand","品牌信任")],
    "Technology":             [("network","網路效應"),("switching","轉換成本"),("data","數據護城河"),("platform","平台鎖定"),("scale","規模優勢")],
    "Consumer Defensive":     [("brand","品牌強度"),("distribution","通路布局"),("pricing","定價權力"),("loyalty","消費者忠誠"),("scale","規模成本")],
    "Consumer Cyclical":      [("brand","品牌強度"),("distribution","通路布局"),("pricing","定價權力"),("loyalty","消費者忠誠"),("scale","規模成本")],
    "Industrials":            [("scale","規模優勢"),("cost","成本優勢"),("ip","智慧財產"),("contracts","長期合約"),("switching","轉換成本")],
    "Energy":                 [("resource","資源品質"),("cost","成本結構"),("infra","基礎設施"),("regulatory","監管特許"),("scale","規模效益")],
    "Communication Services": [("network","網路效應"),("content","內容護城河"),("switching","轉換成本"),("scale","規模優勢"),("brand","品牌忠誠")],
    "Financial Services":     [("trust","品牌信任"),("network","網路效應"),("regulatory","監管牌照"),("switching","轉換成本"),("data","數據優勢")],
    "Utilities":              [("regulatory","監管特許"),("infra","基礎設施"),("scale","規模效益"),("switching","用戶黏性"),("cost","成本結構")],
    "Basic Materials":        [("resource","資源稀缺"),("cost","成本曲線"),("scale","規模效益"),("infra","物流基礎"),("contracts","長期合約")],
}
SECTOR_MOAT_DEFAULT = [
    ("brand","品牌強度"),("switching","轉換成本"),("network","網路效應"),("cost","成本優勢"),("scale","規模優勢"),
]


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ── Suitability gate ──────────────────────────────────────────────────────────
def _suitability(info: dict) -> dict:
    sector = info.get("sector", "")
    if sector in UNSUITABLE_SECTORS:
        status, reason = UNSUITABLE_SECTORS[sector]
        return {"status": status, "reason": reason, "suitable": False}

    eps = float(info.get("trailingEps") or 0)
    if eps <= 0:
        return {"status": "❌ 不適合", "reason": "近期 EPS ≤ 0，DCF 無法計算內在價值", "suitable": False}

    pe = float(info.get("trailingPE") or 0)
    if pe > 80:
        return {
            "status": "⚠️ 部分適合",
            "reason": f"P/E {pe:.0f}x 偏高，成長股特性強，安全邊際易偏負；DCF 僅供參考",
            "suitable": True,
        }

    return {"status": "✅ 適合", "reason": "穩定盈餘、可預測現金流，符合巴菲特 DCF 估值條件", "suitable": True}


# ── 2-stage DCF + terminal value ──────────────────────────────────────────────
def _dcf(eps: float, price: float, wacc: float, g1: float, g2: float, g_t: float) -> dict:
    if eps <= 0 or wacc <= g_t:
        return {}

    # Stage 1: Year 1-5
    eps_y, pv1 = eps, 0.0
    for t in range(1, 6):
        eps_y *= (1 + g1)
        pv1 += eps_y / (1 + wacc) ** t

    # Stage 2: Year 6-10
    eps_y5 = eps * (1 + g1) ** 5
    eps_y, pv2 = eps_y5, 0.0
    for t in range(6, 11):
        eps_y *= (1 + g2)
        pv2 += eps_y / (1 + wacc) ** t

    # Terminal value (Gordon growth model at year 10)
    eps_y10 = eps_y5 * (1 + g2) ** 5
    g_t_safe = min(g_t, wacc - 0.01)
    tv    = eps_y10 * (1 + g_t_safe) / (wacc - g_t_safe)
    pv_tv = tv / (1 + wacc) ** 10

    intrinsic = pv1 + pv2 + pv_tv
    safety = (intrinsic - price) / intrinsic * 100 if intrinsic > 0 else None

    return {
        "intrinsic":    round(intrinsic, 2),
        "safety_margin": round(safety, 1) if safety is not None else None,
        "pv_stage1":    round(pv1, 2),
        "pv_stage2":    round(pv2, 2),
        "pv_terminal":  round(pv_tv, 2),
    }


# ── Sensitivity matrix (5×5) ──────────────────────────────────────────────────
def _sensitivity(eps: float, price: float, wacc: float, g1: float, g_t: float) -> dict:
    wacc_steps = [round(wacc + d, 4) for d in (-0.02, -0.01, 0.00, 0.01, 0.02)]
    g1_steps   = [round(g1   + d, 4) for d in (-0.02, -0.01, 0.00, 0.01, 0.02)]

    matrix = []
    for g in g1_steps:
        row = []
        for w in wacc_steps:
            r = _dcf(eps, price, w, g, max(g - 0.02, 0.01), g_t)
            row.append(r.get("intrinsic"))
        matrix.append(row)

    return {
        "wacc_labels": [f"{w*100:.1f}%" for w in wacc_steps],
        "g1_labels":   [f"{g*100:.1f}%" for g in g1_steps],
        "matrix": matrix,
        "price":  price,
    }


# ── Owner Earnings ────────────────────────────────────────────────────────────
def _owner_earnings(tk: yf.Ticker) -> dict:
    try:
        cf = tk.cashflow
        if cf is None or cf.empty:
            return {}

        col = cf.columns[0]  # Most recent year

        def _find(keywords):
            for idx in cf.index:
                if any(k.lower() in str(idx).lower() for k in keywords):
                    v = cf.loc[idx, col]
                    return float(v) if pd.notna(v) else None
            return None

        ni  = _find(["net income"])
        da  = _find(["depreciation", "amortization"])
        cap = _find(["capital expenditure", "capex", "purchase of property", "purchase of ppe"])

        if ni is None:
            return {}

        da  = da  or 0.0
        cap = cap or 0.0   # yfinance stores capex as negative
        oe  = ni + da + cap

        info   = tk.info or {}
        shares = info.get("sharesOutstanding") or 1
        mktcap = info.get("marketCap") or 1

        return {
            "net_income_b":     round(ni  / 1e9, 2),
            "depreciation_b":   round(da  / 1e9, 2),
            "capex_b":          round(abs(cap) / 1e9, 2),
            "owner_earnings_b": round(oe  / 1e9, 2),
            "oe_per_share":     round(oe  / shares, 2),
            "oe_yield_pct":     round(oe  / mktcap * 100, 2),
        }
    except:
        return {}


# ── ROE history ───────────────────────────────────────────────────────────────
def _roe_history(tk: yf.Ticker, threshold: float = 15.0) -> dict:
    try:
        fin = tk.financials
        bs  = tk.balance_sheet
        if fin is None or bs is None or fin.empty or bs.empty:
            return {}

        records = []
        for col in fin.columns:
            try:
                year = col.year if hasattr(col, "year") else int(str(col)[:4])

                ni = None
                for idx in fin.index:
                    if "net income" in str(idx).lower():
                        v = fin.loc[idx, col]
                        ni = float(v) if pd.notna(v) else None
                        break

                eq = None
                bs_col = col if col in bs.columns else None
                if bs_col is not None:
                    for idx in bs.index:
                        lbl = str(idx).lower()
                        if any(k in lbl for k in ["stockholder", "shareholders equity", "total equity"]):
                            v = bs.loc[idx, bs_col]
                            eq = float(v) if pd.notna(v) else None
                            break

                if ni and eq and eq > 0:
                    records.append({"year": year, "roe": round(ni / eq * 100, 1)})
            except:
                continue

        records.sort(key=lambda x: x["year"])
        avg = round(sum(r["roe"] for r in records) / len(records), 1) if records else None

        return {
            "records":      records,
            "avg_roe":      avg,
            "years_above":  sum(1 for r in records if r["roe"] >= threshold),
            "total_years":  len(records),
            "threshold":    threshold,
        }
    except:
        return {}


# ── Debt safety ───────────────────────────────────────────────────────────────
def _debt_safety(info: dict) -> dict:
    try:
        debt   = float(info.get("totalDebt",   0) or 0)
        cash   = float(info.get("totalCash",   0) or 0)
        ebitda = float(info.get("ebitda",      0) or 0)
        int_cov = info.get("interestCoverage")

        net_debt  = debt - cash
        nd_ebitda = round(net_debt / ebitda, 2) if ebitda > 0 else None

        if nd_ebitda is None:     label = "─"
        elif nd_ebitda < 0:       label = "✅ 淨現金"
        elif nd_ebitda < 1:       label = "✅ 非常安全"
        elif nd_ebitda < 2:       label = "✅ 安全"
        elif nd_ebitda < 3:       label = "⚠️ 適中"
        else:                     label = "❌ 偏高"

        return {
            "total_debt_b":      round(debt     / 1e9, 2),
            "cash_b":            round(cash     / 1e9, 2),
            "net_debt_b":        round(net_debt / 1e9, 2),
            "nd_ebitda":         nd_ebitda,
            "interest_coverage": round(float(int_cov), 1) if int_cov else None,
            "label":             label,
        }
    except:
        return {}


# ── ROIC ─────────────────────────────────────────────────────────────────────
def _roic(tk: yf.Ticker, info: dict) -> dict:
    try:
        fin = tk.financials
        bs  = tk.balance_sheet
        if fin is None or bs is None or fin.empty or bs.empty:
            return {}
        col_f = fin.columns[0]
        col_b = bs.columns[0]
        def _ff(kws):
            for idx in fin.index:
                if any(k.lower() in str(idx).lower() for k in kws):
                    v = fin.loc[idx, col_f]; return float(v) if pd.notna(v) else None
            return None
        def _fb(kws):
            for idx in bs.index:
                if any(k.lower() in str(idx).lower() for k in kws):
                    v = bs.loc[idx, col_b]; return float(v) if pd.notna(v) else None
            return None
        ebit     = _ff(["ebit","operating income","income from operations"])
        tax      = float(info.get("effectiveTaxRate") or 0.21)
        nopat    = ebit * (1 - tax) if ebit else None
        t_assets = _fb(["total assets"])
        cur_liab = _fb(["total current liabilities","current liabilities"])
        cash     = float(info.get("totalCash") or 0)
        if nopat and t_assets and cur_liab:
            ic = t_assets - cur_liab - cash
            if ic > 0:
                roic = round(nopat / ic * 100, 1)
                return {"roic": roic, "nopat_b": round(nopat/1e9,2), "ic_b": round(ic/1e9,2),
                        "label": "優秀" if roic>=15 else "良好" if roic>=10 else "普通"}
        return {}
    except:
        return {}


# ── FCF metrics ───────────────────────────────────────────────────────────────
def _fcf_metrics(tk: yf.Ticker, info: dict) -> dict:
    try:
        cf  = tk.cashflow
        fin = tk.financials
        if cf is None or cf.empty:
            return {}
        col = cf.columns[0]
        def _fc(kws):
            for idx in cf.index:
                if any(k.lower() in str(idx).lower() for k in kws):
                    v = cf.loc[idx, col]; return float(v) if pd.notna(v) else None
            return None
        op_cf = _fc(["operating cash flow","cash from operations","net cash from operating"])
        capex = _fc(["capital expenditure","capex","purchase of property","purchase of ppe"])
        if op_cf is None:
            return {}
        fcf = op_cf + (capex or 0)   # capex is negative in yfinance
        rev = None
        if fin is not None and not fin.empty:
            col_f = fin.columns[0]
            for idx in fin.index:
                if "revenue" in str(idx).lower():
                    v = fin.loc[idx, col_f]; rev = float(v) if pd.notna(v) else None; break
        mktcap     = float(info.get("marketCap") or 1)
        fcf_yield  = round(fcf / mktcap * 100, 2) if mktcap > 0 else None
        fcf_margin = round(fcf / rev * 100, 1) if rev and rev > 0 else None
        return {
            "fcf_b": round(fcf/1e9, 2), "fcf_margin": fcf_margin, "fcf_yield": fcf_yield,
            "op_cf_b": round(op_cf/1e9, 2),
            "quality": "強" if (fcf_margin or 0)>15 else "中" if (fcf_margin or 0)>8 else "弱",
        }
    except:
        return {}


# ── Revenue CAGR ──────────────────────────────────────────────────────────────
def _revenue_cagr(revenue_trend: list, years: int = 5) -> dict:
    if len(revenue_trend) < 2:
        return {}
    s = sorted(revenue_trend, key=lambda x: x["year"])
    n = min(years, len(s) - 1)
    recent, base = s[-1], s[-(n+1)]
    if base["revenue_b"] > 0 and n > 0:
        cagr = ((recent["revenue_b"] / base["revenue_b"]) ** (1/n) - 1) * 100
        return {"cagr": round(cagr,1), "years": n, "from_year": base["year"], "to_year": recent["year"]}
    return {}


# ── Analyst consensus ─────────────────────────────────────────────────────────
def _analyst_consensus(info: dict) -> dict:
    try:
        price  = float(info.get("currentPrice") or info.get("regularMarketPrice") or 0)
        t_mean = info.get("targetMeanPrice")
        t_high = info.get("targetHighPrice")
        t_low  = info.get("targetLowPrice")
        n_ana  = info.get("numberOfAnalystOpinions")
        rec    = info.get("recommendationKey","")
        upside = round((t_mean - price)/price*100, 1) if (t_mean and price > 0) else None
        rec_zh = {"strong_buy":"強力買入","buy":"買入","hold":"持有",
                  "underperform":"表現落後","sell":"賣出"}.get(rec, rec)
        return {"target_mean": t_mean, "target_high": t_high, "target_low": t_low,
                "num_analysts": n_ana, "recommendation": rec_zh, "upside_pct": upside}
    except:
        return {}


# ── Moat AI score (only called in /detail) ───────────────────────────────────
def _moat_score(symbol: str, info: dict) -> dict:
    cache_key = f"moat_{symbol}"
    cached = buffett_cache.get(cache_key)
    if cached:
        return cached

    name     = info.get("longName", symbol)
    sector   = info.get("sector",   "")
    industry = info.get("industry", "")

    prompt = (
        f"你是巴菲特式護城河分析師。評估 {name}（{symbol}）的經濟護城河。\n"
        f"行業：{industry}，板塊：{sector}\n\n"
        "對5個維度各給1-10分，各用一句話說明理由（繁體中文）。\n"
        "只回覆以下 JSON，不要加任何其他文字：\n"
        '{"brand":0,"brand_reason":"","cost":0,"cost_reason":"",'
        '"network":0,"network_reason":"","switching":0,"switching_reason":"",'
        '"scale":0,"scale_reason":""}'
    )

    raw = ask_ai(prompt, "巴菲特護城河分析師") or ""
    try:
        start = raw.find("{")
        end   = raw.rfind("}") + 1
        data  = json.loads(raw[start:end])
        scores = [data.get(k, 0) for k in ("brand", "cost", "network", "switching", "scale")]
        data["total"] = round(sum(scores) / 5, 1)
        buffett_cache.set(cache_key, data, ttl=21600)
        return data
    except:
        return {"total": None, "error": "AI 評分失敗"}


# ── Core: single-stock analysis ───────────────────────────────────────────────
def _analyze(symbol: str, wacc: float, g1: float, g2: float, g_t: float, full: bool) -> dict:
    cache_key = f"buf_{symbol}_{wacc}_{g1}_{g2}_{g_t}_{'f' if full else 's'}"
    cached = buffett_cache.get(cache_key)
    if cached:
        return cached

    try:
        tk   = yf.Ticker(symbol)
        info = tk.info or {}

        price = float(info.get("currentPrice") or info.get("regularMarketPrice") or 0)
        eps   = float(info.get("trailingEps") or 0)
        suit  = _suitability(info)
        dcf   = _dcf(eps, price, wacc, g1, g2, g_t) if (suit["suitable"] and eps > 0) else {}

        result = {
            "symbol":      symbol,
            "name":        info.get("longName", symbol),
            "price":       price,
            "eps":         eps,
            "pe":          info.get("trailingPE"),
            "sector":      info.get("sector", ""),
            "suitability": suit,
            "dcf":         dcf,
        }

        if full:
            result["owner_earnings"] = _owner_earnings(tk)
            result["roe"]            = _roe_history(tk)
            result["debt"]           = _debt_safety(info)
            result["sensitivity"]    = _sensitivity(eps, price, wacc, g1, g_t) if eps > 0 else {}
            result["moat"]           = _moat_score(symbol, info)

        buffett_cache.set(cache_key, result, ttl=21600)
        return result

    except Exception as e:
        return {
            "symbol": symbol, "error": str(e),
            "suitability": {"status": "─", "suitable": False}, "dcf": {}
        }


# ── GET /buffett/scan ─────────────────────────────────────────────────────────
@router.get("/buffett/scan")
def buffett_scan(
    wacc: float = Query(0.095, description="折現率 WACC"),
    g1:   float = Query(0.08,  description="第1-5年成長率"),
    g2:   float = Query(0.04,  description="第6-10年成長率"),
    g_t:  float = Query(0.03,  description="終端成長率"),
    db:   Session = Depends(get_db),
):
    cache_key = f"buf_scan_{wacc}_{g1}_{g2}_{g_t}"
    cached = buffett_cache.get(cache_key)
    if cached:
        return cached

    stocks  = db.query(Watchlist).all()
    symbols = [s.symbol for s in stocks]

    if not symbols:
        return {"stocks": [], "summary": {"total": 0}, "params": {}}

    results = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        futures = {ex.submit(_analyze, sym, wacc, g1, g2, g_t, False): sym for sym in symbols}
        for fut in as_completed(futures):
            results.append(fut.result())

    def _sort_key(r):
        s  = r.get("suitability", {}).get("status", "─")
        sm = r.get("dcf", {}).get("safety_margin") or -999
        order = 0 if s.startswith("✅") else 1 if s.startswith("⚠") else 2
        return (order, -sm)

    results.sort(key=_sort_key)

    suitable_sm = [r["dcf"]["safety_margin"] for r in results
                   if r.get("dcf", {}).get("safety_margin") is not None]

    summary = {
        "total":      len(results),
        "suitable":   sum(1 for r in results if r.get("suitability", {}).get("status", "").startswith("✅")),
        "partial":    sum(1 for r in results if r.get("suitability", {}).get("status", "").startswith("⚠")),
        "unsuitable": sum(1 for r in results if r.get("suitability", {}).get("status", "").startswith("❌")),
        "avg_safety_margin": round(sum(suitable_sm) / len(suitable_sm), 1) if suitable_sm else None,
    }

    response = {
        "stocks":  results,
        "summary": summary,
        "params":  {"wacc": wacc, "g1": g1, "g2": g2, "g_t": g_t},
    }
    buffett_cache.set(cache_key, response, ttl=21600)
    return response


# ── GET /buffett/detail/{ticker} ──────────────────────────────────────────────
@router.get("/buffett/detail/{ticker}")
def buffett_detail(
    ticker: str,
    wacc: float = Query(0.095),
    g1:   float = Query(0.08),
    g2:   float = Query(0.04),
    g_t:  float = Query(0.03),
):
    return _analyze(ticker.upper(), wacc, g1, g2, g_t, full=True)


# ── GET /buffett/presets ── list available presets ────────────────────────────
@router.get("/buffett/presets")
def buffett_presets():
    return {k: {"name": v["name"], "desc": v["desc"], "count": len(v["symbols"])}
            for k, v in PRESET_LISTS.items()}


# ── GET /buffett/preset/{name} ────────────────────────────────────────────────
@router.get("/buffett/preset/{name}")
def buffett_preset(
    name: str,
    wacc: float = Query(0.095),
    g1:   float = Query(0.08),
    g2:   float = Query(0.04),
    g_t:  float = Query(0.03),
):
    preset = PRESET_LISTS.get(name)
    if not preset:
        return {"error": f"找不到名單：{name}，可用：{list(PRESET_LISTS.keys())}"}

    cache_key = f"buf_preset_{name}_{wacc}_{g1}_{g2}_{g_t}"
    cached = buffett_cache.get(cache_key)
    if cached:
        return cached

    symbols = preset["symbols"]
    results = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = {ex.submit(_analyze, sym, wacc, g1, g2, g_t, False): sym for sym in symbols}
        for fut in as_completed(futures):
            results.append(fut.result())

    results.sort(key=lambda r: (
        0 if r.get("suitability", {}).get("status", "").startswith("✅") else
        1 if r.get("suitability", {}).get("status", "").startswith("⚠") else 2,
        -(r.get("dcf", {}).get("safety_margin") or -999)
    ))

    suitable_sm = [r["dcf"]["safety_margin"] for r in results
                   if r.get("dcf", {}).get("safety_margin") is not None]

    response = {
        "preset_name": preset["name"],
        "preset_desc": preset["desc"],
        "stocks":  results,
        "summary": {
            "total":      len(results),
            "suitable":   sum(1 for r in results if r.get("suitability", {}).get("status", "").startswith("✅")),
            "partial":    sum(1 for r in results if r.get("suitability", {}).get("status", "").startswith("⚠")),
            "unsuitable": sum(1 for r in results if r.get("suitability", {}).get("status", "").startswith("❌")),
            "avg_safety_margin": round(sum(suitable_sm) / len(suitable_sm), 1) if suitable_sm else None,
            "top_picks": [r["symbol"] for r in results
                          if r.get("suitability", {}).get("status", "").startswith("✅")
                          and (r.get("dcf", {}).get("safety_margin") or 0) >= 25][:5],
        },
        "params": {"wacc": wacc, "g1": g1, "g2": g2, "g_t": g_t},
    }
    buffett_cache.set(cache_key, response, ttl=43200)  # 12h cache for presets
    return response


# ── GET /buffett/batch ── arbitrary list of tickers ──────────────────────────
@router.get("/buffett/batch")
def buffett_batch(
    symbols: str = Query(..., description="逗號分隔代碼，如 AAPL,MSFT,GOOGL"),
    wacc: float = Query(0.095),
    g1:   float = Query(0.08),
    g2:   float = Query(0.04),
    g_t:  float = Query(0.03),
):
    raw = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    # Deduplicate, cap at 60 to avoid abuse
    sym_list = list(dict.fromkeys(raw))[:60]

    if not sym_list:
        return {"error": "請提供股票代碼"}

    cache_key = f"buf_batch_{'_'.join(sym_list)}_{wacc}_{g1}_{g2}_{g_t}"
    cached = buffett_cache.get(cache_key)
    if cached:
        return cached

    results = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        futures = {ex.submit(_analyze, sym, wacc, g1, g2, g_t, False): sym for sym in sym_list}
        for fut in as_completed(futures):
            results.append(fut.result())

    results.sort(key=lambda r: (
        0 if r.get("suitability", {}).get("status", "").startswith("✅") else
        1 if r.get("suitability", {}).get("status", "").startswith("⚠") else 2,
        -(r.get("dcf", {}).get("safety_margin") or -999)
    ))

    suitable_sm = [r["dcf"]["safety_margin"] for r in results
                   if r.get("dcf", {}).get("safety_margin") is not None]

    response = {
        "stocks":  results,
        "summary": {
            "total":      len(results),
            "suitable":   sum(1 for r in results if r.get("suitability", {}).get("status", "").startswith("✅")),
            "partial":    sum(1 for r in results if r.get("suitability", {}).get("status", "").startswith("⚠")),
            "unsuitable": sum(1 for r in results if r.get("suitability", {}).get("status", "").startswith("❌")),
            "avg_safety_margin": round(sum(suitable_sm) / len(suitable_sm), 1) if suitable_sm else None,
        },
        "params": {"wacc": wacc, "g1": g1, "g2": g2, "g_t": g_t},
    }
    buffett_cache.set(cache_key, response, ttl=21600)
    return response


# ════════════════════════════════════════════════════════════════════════════
# RESEARCH REPORT GENERATION
# ════════════════════════════════════════════════════════════════════════════

def _safe_json(raw: str) -> dict:
    try:
        s = raw.find("{"); e = raw.rfind("}") + 1
        return json.loads(raw[s:e]) if s >= 0 else {}
    except:
        return {}


def _revenue_trend(tk: yf.Ticker) -> list:
    try:
        fin = tk.financials
        if fin is None or fin.empty:
            return []
        rev_row = next((i for i in fin.index if "revenue" in str(i).lower()), None)
        if rev_row is None:
            return []
        records = []
        for col in fin.columns:
            v = fin.loc[rev_row, col]
            if pd.notna(v):
                yr = col.year if hasattr(col, "year") else int(str(col)[:4])
                records.append({"year": yr, "revenue_b": round(float(v) / 1e9, 1)})
        records.sort(key=lambda x: x["year"])
        for i in range(1, len(records)):
            prev = records[i-1]["revenue_b"]
            if prev > 0:
                records[i]["yoy_pct"] = round((records[i]["revenue_b"] - prev) / prev * 100, 1)
        return records
    except:
        return []


def _ai_thesis_business(info: dict, fin_ctx: dict) -> dict:
    name     = info.get("longName", "")
    symbol   = info.get("symbol", "")
    sector   = info.get("sector", "")
    industry = info.get("industry", "")
    biz      = (info.get("longBusinessSummary") or "")[:500]
    price    = float(info.get("currentPrice") or 0)
    pe       = info.get("trailingPE")
    fpe      = info.get("forwardPE")
    rev_cagr = fin_ctx.get("rev_cagr", {}).get("cagr", "─")
    roic_v   = fin_ctx.get("roic", {}).get("roic", "─")
    fcf_m    = fin_ctx.get("fcf", {}).get("fcf_margin", "─")
    prompt = (
        f"你是對沖基金分析師，輸出判斷型（非描述型）繁體中文投資備忘錄。\n"
        f"公司：{name}（{symbol}）板塊：{sector} | 行業：{industry}\n"
        f"現價 ${price} | PE {pe} | 預期PE {fpe} | 營收CAGR {rev_cagr}% | ROIC {roic_v}% | FCF Margin {fcf_m}%\n"
        f"業務：{biz}\n\n"
        "重要：必須輸出判斷和立場，不能只描述事實。用具體數字支撐論點。\n"
        "回答JSON（不加任何其他文字）：\n"
        '{"one_liner":"一句話投資論點（20字內）",'
        '"company_overview":"120字：淺顯易懂的公司介紹，說明主要業務、核心產品/服務、市場地位，避免術語",'
        '"bull_case":"多頭情境：3個具體催化劑，帶數字或時間",'
        '"base_case":"基本情境：核心假設和合理預期",'
        '"bear_case":"空頭情境：3個具體下行風險，帶數字",'
        '"why_market_wrong":"100字：市場當前主要誤解或過度悲觀/樂觀的具體原因，必須有明確立場",'
        '"revenue_segments":[{"name":"業務名稱","pct":"佔比%","trend":"成長|持平|下滑"}],'
        '"growth_drivers":[{"driver":"驅動力名稱","description":"說明","timeline":"時間軸","impact_level":"High|Medium|Low"}]}'
    )
    return _safe_json(ask_ai(prompt, "對沖基金首席分析師") or "")


def _ai_moat_quality(info: dict, moat_dims: list, fin_ctx: dict) -> dict:
    name     = info.get("longName", "")
    symbol   = info.get("symbol", "")
    sector   = info.get("sector", "")
    industry = info.get("industry", "")
    roic_v   = fin_ctx.get("roic", {}).get("roic", "─")
    fcf_m    = fin_ctx.get("fcf", {}).get("fcf_margin", "─")
    avg_roe  = fin_ctx.get("roe", {}).get("avg_roe", "─")
    debt_lbl = fin_ctx.get("debt", {}).get("label", "─")
    rev_cagr = fin_ctx.get("rev_cagr", {}).get("cagr", "─")
    dims_str = "、".join(lbl for _, lbl in moat_dims)
    dim_json = json.dumps([{"key": k, "label": lbl} for k, lbl in moat_dims], ensure_ascii=False)
    prompt = (
        f"你是對沖基金分析師，輸出判斷型繁體中文分析。\n"
        f"公司：{name}（{symbol}），板塊：{sector}，行業：{industry}\n"
        f"ROIC {roic_v}% | FCF Margin {fcf_m}% | 平均ROE {avg_roe}% | 債務：{debt_lbl} | 營收CAGR {rev_cagr}%\n\n"
        f"根據此行業特性，對以下護城河維度各評1-10分：{dims_str}\n"
        f"維度清單：{dim_json}\n\n"
        "回答JSON（不加任何其他文字）：\n"
        '{"moat_scores":[{"key":"","label":"","score":0,"reason":"一句話說明（25字內）"}],'
        '"moat_thesis":"120字：整體護城河論述，核心競爭優勢為何難被複製",'
        '"quality_score":0,"quality_verdict":"財務品質一句話判斷（30字內）",'
        '"quality_narrative":"100字：從ROIC/FCF/ROE判斷公司資本配置能力和盈利品質",'
        '"industry_summary":"120字：淺顯易懂的產業現況介紹，說明這個行業在做什麼、規模多大、成長趨勢如何，適合一般投資人閱讀",'
        '"pest_brief":{"P":"政治監管面：50字，說明主要政策或監管影響","E":"經濟面：50字，說明總體經濟對此行業的影響","S":"社會面：50字，說明人口/消費趨勢影響","T":"科技面：50字，說明技術變革帶來的機會或威脅"},'
        '"competitive_brief":"80字：此行業的競爭格局，主要玩家、進入壁壘、競爭激烈程度"}'
    )
    return _safe_json(ask_ai(prompt, "對沖基金首席分析師") or "")


def _ai_action_risks(info: dict, dcf: dict, consensus: dict, ai_a: dict) -> dict:
    name      = info.get("longName", "")
    symbol    = info.get("symbol", "")
    price     = float(info.get("currentPrice") or info.get("regularMarketPrice") or 0)
    intrinsic = dcf.get("intrinsic") or 0
    sm        = dcf.get("safety_margin")
    target    = consensus.get("target_mean") or 0
    rec       = consensus.get("recommendation", "")
    thesis    = ai_a.get("one_liner", "")
    bull      = ai_a.get("bull_case", "")
    bear      = ai_a.get("bear_case", "")
    why_wrong = ai_a.get("why_market_wrong", "")
    buy_lo    = round(intrinsic * 0.70, 1) if intrinsic else round(price * 0.85, 1)
    buy_hi    = round(intrinsic * 0.80, 1) if intrinsic else round(price * 0.95, 1)
    prompt = (
        f"你是對沖基金風控主管，輸出判斷型繁體中文操作指引。\n"
        f"公司：{name}（{symbol}）現價 ${price}\n"
        f"DCF 內在價值 ${intrinsic:.1f} | 安全邊際 {sm}%\n"
        f"分析師共識目標價 ${target} | 評等：{rec}\n"
        f"投資論點：{thesis}\n多頭：{bull}\n空頭：{bear}\n市場誤解：{why_wrong}\n\n"
        "回答JSON（不加任何其他文字）：\n"
        f'{{"entry_low":{buy_lo},"entry_high":{buy_hi},'
        '"add_zone":"加碼條件（跌幅%或具體價位）",'
        '"trim_zone":"減碼條件（漲幅%或具體價位）",'
        '"exit_price":"停損條件（價格或論點失效的具體訊號）",'
        '"position_note":"倉位建議（輕倉5-10%|中倉10-15%|重倉15%+，說明理由）",'
        '"verdict":"買入區間|留意追蹤|合理價位|明顯高估（擇一）",'
        '"thesis_statement":"150字：完整投資論點，引用至少3個具體數字，說明市場誤解",'
        '"risks":[{"title":"","detail":"60字","kill_signal":"護城河受損的具體訊號","monitor_metric":"需每季追蹤的指標"}],'
        '"monitor_metrics":["關鍵監控指標1","指標2","指標3"]}}'
    )
    return _safe_json(ask_ai(prompt, "對沖基金風控主管") or "")


# (old _ai_overview_industry, _ai_moat_risks, _ai_conclusion replaced above)


def _signal_from_sm(sm):
    if sm is None: return "─ 合理價位"
    if sm >= 25:   return "✓ 買入區間"
    if sm >= 10:   return "△ 留意追蹤"
    if sm >= -10:  return "─ 合理價位"
    return "✕ 明顯高估"


def _generate_report(symbol: str, wacc: float, g1: float, g2: float, g_t: float, db: Session) -> dict:
    symbol   = symbol.upper()
    analysis = _analyze(symbol, wacc, g1, g2, g_t, full=True)
    if analysis.get("error"):
        raise ValueError(analysis["error"])

    tk   = yf.Ticker(symbol)
    info = tk.info or {}
    info["symbol"] = symbol
    dcf  = analysis.get("dcf", {})
    roe  = analysis.get("roe", {})
    debt = analysis.get("debt", {})
    oe   = analysis.get("owner_earnings", {})

    # Extended financial data
    roic_data = _roic(tk, info)
    fcf_data  = _fcf_metrics(tk, info)
    rev_trend = _revenue_trend(tk)
    rev_cagr  = _revenue_cagr(rev_trend)
    consensus = _analyst_consensus(info)
    sector    = info.get("sector", "")
    moat_dims = SECTOR_MOAT_DIMS.get(sector, SECTOR_MOAT_DEFAULT)
    fin_ctx   = {"rev_cagr": rev_cagr, "roic": roic_data, "fcf": fcf_data, "roe": roe, "debt": debt}

    # Parallel AI calls A + B
    with ThreadPoolExecutor(max_workers=2) as ex:
        fut_a = ex.submit(_ai_thesis_business, info, fin_ctx)
        fut_b = ex.submit(_ai_moat_quality, info, moat_dims, fin_ctx)
        ai_a  = fut_a.result()
        ai_b  = fut_b.result()

    # Serial: action + risks
    ai_c = _ai_action_risks(info, dcf, consensus, ai_a)

    # ── Pack into DB columns ───────────────────────────────────────────────────
    overview_json = json.dumps({
        "one_liner":        ai_a.get("one_liner",""),
        "company_overview": ai_a.get("company_overview",""),
        "bull_case":        ai_a.get("bull_case",""),
        "base_case":        ai_a.get("base_case",""),
        "bear_case":        ai_a.get("bear_case",""),
        "why_market_wrong": ai_a.get("why_market_wrong",""),
    }, ensure_ascii=False)

    industry_json = json.dumps({
        "industry_summary":  ai_b.get("industry_summary",""),
        "pest_brief":        ai_b.get("pest_brief",{}),
        "competitive_brief": ai_b.get("competitive_brief",""),
        "revenue_segments":  ai_a.get("revenue_segments",[]),
        "growth_drivers":    ai_a.get("growth_drivers",[]),
    }, ensure_ascii=False)

    financials_json = json.dumps({
        "revenue_trend": rev_trend, "rev_cagr": rev_cagr,
        "roic": roic_data, "fcf": fcf_data, "roe": roe,
        "owner_earnings": oe, "debt": debt,
        "eps": analysis.get("eps"), "pe": analysis.get("pe"),
        "forward_pe": info.get("forwardPE"),
        "gross_margin": round(float(info.get("grossMargins") or 0)*100, 1),
        "quality_score":     ai_b.get("quality_score"),
        "quality_verdict":   ai_b.get("quality_verdict",""),
        "quality_narrative": ai_b.get("quality_narrative",""),
    }, ensure_ascii=False)

    moat_json = json.dumps({
        "sector":     sector,
        "dimensions": moat_dims,
        "scores":     ai_b.get("moat_scores",[]),
        "thesis":     ai_b.get("moat_thesis",""),
    }, ensure_ascii=False)

    growth_json = json.dumps({
        "drivers":   ai_a.get("growth_drivers",[]),
        "rev_trend": rev_trend,
        "rev_cagr":  rev_cagr,
    }, ensure_ascii=False)

    valuation_json = json.dumps({
        "dcf":         dcf,
        "sensitivity": analysis.get("sensitivity",{}),
        "price":       analysis.get("price"),
        "forward_pe":  info.get("forwardPE"),
        "trailing_pe": info.get("trailingPE"),
        "ev_ebitda":   info.get("enterpriseToEbitda"),
        "fcf_yield":   fcf_data.get("fcf_yield"),
        "consensus":   consensus,
    }, ensure_ascii=False)

    risks_raw = ai_c.get("risks",[])
    if not isinstance(risks_raw, list):
        risks_raw = []
    risks_json = json.dumps(risks_raw, ensure_ascii=False)

    conclusion_json = json.dumps({
        "verdict":          ai_c.get("verdict",""),
        "entry_low":        ai_c.get("entry_low"),
        "entry_high":       ai_c.get("entry_high"),
        "add_zone":         ai_c.get("add_zone",""),
        "trim_zone":        ai_c.get("trim_zone",""),
        "exit_price":       ai_c.get("exit_price",""),
        "position_note":    ai_c.get("position_note",""),
        "thesis_statement": ai_c.get("thesis_statement",""),
        "monitor_metrics":  ai_c.get("monitor_metrics",[]),
    }, ensure_ascii=False)

    sm     = dcf.get("safety_margin")
    signal = ai_c.get("verdict") or _signal_from_sm(sm)

    row = BuffettReport(
        symbol=symbol, company_name=info.get("longName", symbol),
        generated_at=datetime.datetime.utcnow(),
        wacc=wacc, g1=g1, g2=g2,
        price=analysis.get("price"), safety_margin=sm, signal=signal,
        overview=overview_json, industry=industry_json,
        financials=financials_json, moat=moat_json, growth=growth_json,
        valuation=valuation_json, risks=risks_json, conclusion=conclusion_json,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _report_to_dict(row)


def _report_to_dict(row: BuffettReport) -> dict:
    def _j(s):
        try: return json.loads(s) if s else {}
        except: return {}
    return {
        "id": row.id, "symbol": row.symbol, "company_name": row.company_name,
        "generated_at": row.generated_at.strftime("%Y-%m-%d %H:%M") if row.generated_at else "",
        "wacc": row.wacc, "g1": row.g1, "g2": row.g2,
        "price": row.price, "safety_margin": row.safety_margin, "signal": row.signal,
        "overview": _j(row.overview), "industry": _j(row.industry),
        "financials": _j(row.financials), "moat": _j(row.moat),
        "growth": _j(row.growth), "valuation": _j(row.valuation),
        "risks": _j(row.risks), "conclusion": _j(row.conclusion),
    }


# ── POST /buffett/report/{ticker} ─────────────────────────────────────────────
@router.post("/buffett/report/{ticker}")
def generate_report(
    ticker: str,
    wacc: float = Query(0.095), g1: float = Query(0.08),
    g2: float = Query(0.04),   g_t: float = Query(0.03),
    db: Session = Depends(get_db),
):
    try:
        return _generate_report(ticker.upper(), wacc, g1, g2, g_t, db)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ── GET /buffett/reports ──────────────────────────────────────────────────────
@router.get("/buffett/reports")
def list_reports(symbol: str = Query(None), db: Session = Depends(get_db)):
    q = db.query(BuffettReport)
    if symbol:
        q = q.filter(BuffettReport.symbol == symbol.upper())
    rows = q.order_by(BuffettReport.generated_at.desc()).all()
    return [_report_to_dict(r) for r in rows]


# ── GET /buffett/report/{id} ──────────────────────────────────────────────────
@router.get("/buffett/report/{report_id}")
def get_report(report_id: int, db: Session = Depends(get_db)):
    row = db.query(BuffettReport).filter(BuffettReport.id == report_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="報告不存在")
    return _report_to_dict(row)


# ── DELETE /buffett/report/{id} ───────────────────────────────────────────────
@router.delete("/buffett/report/{report_id}")
def delete_report(report_id: int, db: Session = Depends(get_db)):
    row = db.query(BuffettReport).filter(BuffettReport.id == report_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="報告不存在")
    db.delete(row); db.commit()
    return {"ok": True, "deleted_id": report_id}


# ── POST /buffett/monitor/{ticker} ── 手動論點監控 ──────────────────────────────
@router.post("/buffett/monitor/{ticker}")
def monitor_thesis(ticker: str, db: Session = Depends(get_db)):
    """手動觸發投資論點監控，比對最新市況與報告論點"""
    row = db.query(BuffettReport).filter(
        BuffettReport.symbol == ticker.upper()
    ).order_by(BuffettReport.generated_at.desc()).first()
    if not row:
        raise HTTPException(status_code=404, detail="尚未生成研究報告，請先生成")
    try:
        tk        = yf.Ticker(ticker.upper())
        info      = tk.info or {}
        cur_price = float(info.get("currentPrice") or info.get("regularMarketPrice") or 0)
        rep       = _report_to_dict(row)
        conc      = rep.get("conclusion") or {}
        entry_lo  = conc.get("entry_low")  or 0
        entry_hi  = conc.get("entry_high") or 0
        thesis    = conc.get("thesis_statement", "")[:300]
        risks     = rep.get("risks") or []
        kill_sigs = [r.get("kill_signal","") for r in risks if isinstance(r, dict)]
        pct_chg   = round((cur_price - (row.price or cur_price)) / (row.price or cur_price) * 100, 1) if row.price else 0

        if entry_hi > 0:
            if entry_lo <= cur_price <= entry_hi:
                price_status = "✅ 處於買入區間"
            elif cur_price < entry_lo:
                price_status = f"📉 低於買入下限 {round((entry_lo-cur_price)/entry_lo*100,1)}%"
            else:
                price_status = f"📈 高於買入上限 {round((cur_price-entry_hi)/entry_hi*100,1)}%"
        else:
            price_status = "─ 無買入區間"

        prompt = (
            f"你是對沖基金風控主管，使用繁體中文，輸出判斷型分析。\n"
            f"公司：{info.get('longName', ticker)}（{ticker}）\n"
            f"現價：${cur_price}（報告生成時 ${row.price or '?'}，變化 {pct_chg:+.1f}%）\n"
            f"報告日期：{row.generated_at.strftime('%Y-%m-%d')}\n"
            f"原投資論點：{thesis}\n"
            f"失效訊號：{'；'.join(s for s in kill_sigs if s)}\n\n"
            "根據目前股價變化，快速評估投資論點是否仍然有效。\n"
            "回答JSON（不加其他文字）：\n"
            '{"thesis_status":"完整|注意|受損","summary":"80字：論點現況判斷",'
            '"action":"持有|加碼|減碼|重新評估","reason":"40字說明"}'
        )
        monitor = _safe_json(ask_ai(prompt, "對沖基金風控主管") or "")

        return {
            "symbol":          ticker.upper(),
            "current_price":   cur_price,
            "price_change_pct": pct_chg,
            "report_date":     row.generated_at.strftime("%Y-%m-%d"),
            "entry_range":     {"low": entry_lo, "high": entry_hi},
            "price_status":    price_status,
            "thesis_status":   monitor.get("thesis_status","─"),
            "summary":         monitor.get("summary",""),
            "action":          monitor.get("action","─"),
            "reason":          monitor.get("reason",""),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
