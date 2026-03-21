"""
Sector HF Research Framework — FastAPI Router
P1: FRED 四產業（製造業 / 能源 / 消費 / 金融）供需分析
P2: ETF 動能軌（8 產業）— YoY Z-score 動能分

Endpoint:
  GET /sector/snapshot   — 12 產業供需快照（cache 6h）
"""
import os
import requests
import datetime
from typing import Optional
from fastapi import APIRouter
from pydantic import BaseModel
from utils.cache import market_cache
from utils.ai_helpers import ask_ai

try:
    import pandas as pd
    _PD_OK = True
except ImportError:
    _PD_OK = False

try:
    import yfinance as yf
    _YF_OK = True
except ImportError:
    _YF_OK = False

router = APIRouter(prefix="/sector", tags=["sector"])

FRED_KEY  = os.getenv("FRED_API_KEY")
FRED_BASE = "https://api.stlouisfed.org/fred/series/observations"
CACHE_KEY = "sector_snapshot"
CACHE_TTL = 6 * 3600   # 6 hours

# ── FRED series definitions ───────────────────────────────────────────────────
# Each entry: (series_id, calc_method, direction_coeff)
#   calc_method: "pct"  → YoY % change = pct_change(12)*100
#                "diff" → YoY diff     = diff(12)
#   direction:   +1 = rising is positive signal, -1 = rising is negative

FRED_SECTORS = {
    "manufacturing": {
        "name":  "製造業",
        "name_en": "Manufacturing",
        "demand": [
            ("AMTMNO",       "pct",  +1),   # 製造業新訂單
            ("MANEMP",       "pct",  +1),   # 製造業就業人數
        ],
        "supply": [
            ("IPMAN",        "pct",  +1),   # 工業生產指數
            ("PCUOMFGOMFG",  "pct",  +1),   # 製造業PPI
        ],
    },
    "energy": {
        "name":  "能源",
        "name_en": "Energy",
        "demand": [
            ("DCOILWTICO",   "pct",  +1),   # WTI 原油 (daily → monthly)
            ("IPG2211A2N",   "pct",  +1),   # 工業用電量
        ],
        "supply": [
            ("MHHNGSP",      "pct",  +1),   # 天然氣出廠價
            ("IPMINE",       "pct",  +1),   # 礦業生產指數
        ],
    },
    "consumer": {
        "name":  "消費",
        "name_en": "Consumer",
        "demand": [
            ("RSXFS",        "pct",  +1),   # 零售銷售（剔除食品服務）
            ("UMCSENT",      "pct",  +1),   # 密大消費者信心
        ],
        "supply": [
            ("CPIAUCSL",     "pct",  -1),   # CPI（上升壓縮實質消費）
            ("CES0500000003","pct",  +1),   # 非農平均時薪
        ],
    },
    "financial": {
        "name":  "金融",
        "name_en": "Financial",
        "demand": [
            ("TOTLL",             "pct",  +1),   # 商業銀行總貸款
            ("CCLACBW027SBOG",    "pct",  +1),   # 消費信貸（週頻→月）
        ],
        "supply": [
            ("T10Y2Y",            "diff", +1),   # 殖利率曲線（正斜率有利金融）
            ("BAMLH0A0HYM2",      "diff", -1),   # HY 利差（擴大=供給收緊）
        ],
    },
}

# ETF 軌（P2 實作，P1 佔位）
ETF_SECTORS = [
    {"id": "tech",        "name": "科技",   "name_en": "Technology",    "etf": "XLK"},
    {"id": "semis",       "name": "半導體", "name_en": "Semiconductors","etf": "SOXX"},
    {"id": "health",      "name": "醫療",   "name_en": "Healthcare",    "etf": "XLV"},
    {"id": "industrial",  "name": "工業",   "name_en": "Industrial",    "etf": "XLI"},
    {"id": "materials",   "name": "材料",   "name_en": "Materials",     "etf": "XLB"},
    {"id": "utilities",   "name": "公用事業","name_en": "Utilities",    "etf": "XLU"},
    {"id": "comms",       "name": "通訊",   "name_en": "Communication", "etf": "XLC"},
    {"id": "realestate",  "name": "房地產", "name_en": "Real Estate",   "etf": "XLRE"},
]

GAP_HIGH =  1.5   # > +1.5 → 🔥 供不應求
GAP_LOW  = -1.5   # < -1.5 → 📉 供過於求


# ── FRED fetching ─────────────────────────────────────────────────────────────

def _fetch_fred_series(series_id: str, start: str) -> "Optional[pd.Series]":
    """
    Fetch FRED observations from `start` to today.
    Returns a monthly pd.Series indexed by period, or None on failure.
    """
    if not FRED_KEY or not _PD_OK:
        return None
    try:
        r = requests.get(FRED_BASE, params={
            "series_id":        series_id,
            "api_key":          FRED_KEY,
            "file_type":        "json",
            "observation_start": start,
            "sort_order":       "asc",
        }, timeout=20)
        if r.status_code != 200:
            return None
        obs = r.json().get("observations", [])
        if not obs:
            return None

        dates, vals = [], []
        for o in obs:
            try:
                v = float(o["value"])
                dates.append(pd.Timestamp(o["date"]))
                vals.append(v)
            except (ValueError, KeyError):
                continue

        if not dates:
            return None

        s = pd.Series(vals, index=pd.DatetimeIndex(dates))
        # Resample to monthly (last value of each month)
        s = s.resample("MS").last()
        s = s.dropna()
        return s if len(s) >= 12 else None

    except Exception:
        return None


def _z_score_series(yoy: "pd.Series", window: int = 60, min_periods: int = 24) -> "pd.Series":
    """5-year rolling Z-score, clipped to (-5, +5)."""
    mu  = yoy.rolling(window=window, min_periods=min_periods).mean()
    std = yoy.rolling(window=window, min_periods=min_periods).std()
    z   = (yoy - mu) / std.replace(0, float("nan"))
    return z.clip(-5, 5)


def _compute_indicator_z(series_id: str, calc: str, direction: int,
                          start: str) -> Optional[float]:
    """
    Fetch one FRED series → YoY → rolling Z-score → latest value × direction.
    Returns float or None.
    """
    s = _fetch_fred_series(series_id, start)
    if s is None:
        return None

    try:
        if calc == "pct":
            yoy = s.pct_change(12) * 100
        else:   # "diff"
            yoy = s.diff(12)

        z = _z_score_series(yoy)
        latest = z.dropna().iloc[-1] if len(z.dropna()) > 0 else None
        if latest is None:
            return None
        return round(float(latest) * direction, 3)
    except Exception:
        return None


def _score_group(indicators: list, start: str) -> tuple[Optional[float], list]:
    """
    Compute average z-score for a group (demand or supply).
    Returns (avg_score_or_None, list_of_individual_scores).
    """
    scores = []
    details = []
    for sid, calc, direction in indicators:
        z = _compute_indicator_z(sid, calc, direction, start)
        details.append({"series": sid, "z": z})
        if z is not None:
            scores.append(z)

    avg = round(sum(scores) / len(scores), 2) if scores else None
    return avg, details


# ── Status classification ─────────────────────────────────────────────────────

def _classify_gap(gap: Optional[float]) -> dict:
    if gap is None:
        return {"status": "—", "label": "資料不足", "color": "#555"}
    if gap > GAP_HIGH:
        return {"status": "🔥", "label": "供不應求", "color": "#86efac"}
    if gap < GAP_LOW:
        return {"status": "📉", "label": "供過於求", "color": "#fca5a5"}
    return {"status": "⚖️", "label": "供需平衡", "color": "#fcd34d"}


# ── FRED sector compute ───────────────────────────────────────────────────────

def _compute_fred_sector(sector_id: str, cfg: dict, start: str) -> dict:
    demand_score, demand_detail = _score_group(cfg["demand"], start)
    supply_score, supply_detail = _score_group(cfg["supply"], start)

    gap = None
    if demand_score is not None and supply_score is not None:
        gap = round(demand_score - supply_score, 2)
    elif demand_score is not None:
        gap = demand_score
    elif supply_score is not None:
        gap = -supply_score

    cls = _classify_gap(gap)
    return {
        "id":            sector_id,
        "name":          cfg["name"],
        "name_en":       cfg["name_en"],
        "track":         "FRED",
        "demand_score":  demand_score,
        "supply_score":  supply_score,
        "gap":           gap,
        "status":        cls["status"],
        "status_label":  cls["label"],
        "color":         cls["color"],
        "indicators": {
            "demand": demand_detail,
            "supply": supply_detail,
        },
    }


# ── ETF momentum track (P2) ───────────────────────────────────────────────────

def _fetch_etf_monthly(ticker: str, start: str) -> "Optional[pd.Series]":
    """
    Fetch ETF adjusted close prices via yfinance, resample to monthly.
    Returns monthly pd.Series or None.
    """
    if not _YF_OK or not _PD_OK:
        return None
    try:
        hist = yf.Ticker(ticker).history(start=start, interval="1mo")
        if hist.empty or len(hist) < 14:
            # fallback: daily → resample
            hist = yf.Ticker(ticker).history(start=start)
            if hist.empty:
                return None
            hist = hist["Close"].resample("MS").last()
        else:
            hist = hist["Close"]
        hist = hist.dropna()
        return hist if len(hist) >= 14 else None
    except Exception:
        return None


def _compute_etf_sector(cfg: dict, start: str) -> dict:
    """
    ETF momentum track:
      1. Monthly price series
      2. YoY % = pct_change(12) * 100
      3. 5-year rolling Z-score, clip(-5,+5)
      4. momentum_score = latest z-score
      Gap = momentum_score (single signal, no demand/supply split)
    """
    ticker = cfg["etf"]
    s = _fetch_etf_monthly(ticker, start)

    momentum_score = None
    yoy_pct        = None

    if s is not None:
        try:
            yoy  = s.pct_change(12) * 100
            z    = _z_score_series(yoy)
            clean = z.dropna()
            if len(clean) > 0:
                momentum_score = round(float(clean.iloc[-1]), 2)
            # Raw YoY % for display
            yoy_clean = yoy.dropna()
            if len(yoy_clean) > 0:
                yoy_pct = round(float(yoy_clean.iloc[-1]), 1)
        except Exception:
            pass

    gap = momentum_score
    cls = _classify_gap(gap)

    # ETF track: relabel status for momentum context
    if gap is not None:
        if gap > GAP_HIGH:
            label = "強勢動能"
        elif gap < GAP_LOW:
            label = "弱勢動能"
        else:
            label = "中性動能"
    else:
        label = "資料不足"

    return {
        "id":             cfg["id"],
        "name":           cfg["name"],
        "name_en":        cfg["name_en"],
        "track":          "ETF",
        "etf":            ticker,
        "demand_score":   momentum_score,   # momentum as demand proxy
        "supply_score":   None,
        "gap":            gap,
        "momentum_score": momentum_score,
        "yoy_pct":        yoy_pct,
        "status":         cls["status"],
        "status_label":   label,
        "color":          cls["color"],
        "indicators":     {"momentum": {"series": ticker, "yoy_pct": yoy_pct, "z": momentum_score}},
    }


# ── Main snapshot builder ─────────────────────────────────────────────────────

def _build_snapshot() -> dict:
    # 7 years back to ensure ≥ 60 months of rolling window data
    start = (datetime.date.today() - datetime.timedelta(days=365 * 7)).strftime("%Y-%m-%d")

    sectors = []

    # FRED 四產業
    for sid, cfg in FRED_SECTORS.items():
        try:
            s = _compute_fred_sector(sid, cfg, start)
        except Exception as e:
            s = {
                "id": sid, "name": cfg["name"], "name_en": cfg["name_en"],
                "track": "FRED", "demand_score": None, "supply_score": None,
                "gap": None, "status": "—", "status_label": f"錯誤: {str(e)[:40]}",
                "color": "#555", "indicators": {},
            }
        sectors.append(s)

    # ETF 八產業（P2 實作）
    for cfg in ETF_SECTORS:
        try:
            s = _compute_etf_sector(cfg, start)
        except Exception as e:
            s = {
                "id": cfg["id"], "name": cfg["name"], "name_en": cfg["name_en"],
                "track": "ETF", "etf": cfg["etf"],
                "demand_score": None, "supply_score": None,
                "gap": None, "momentum_score": None, "yoy_pct": None,
                "status": "—", "status_label": f"錯誤: {str(e)[:40]}",
                "color": "#555", "indicators": {},
            }
        sectors.append(s)

    return {
        "sectors":      sectors,
        "fred_count":   4,
        "etf_count":    8,
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


# ── Trend series builder ──────────────────────────────────────────────────────

def _build_fred_trend(sector_id: str) -> dict:
    """Return 5-year monthly time series: demand_z, supply_z, gap per month."""
    cfg = FRED_SECTORS[sector_id]
    start = (datetime.date.today() - datetime.timedelta(days=365 * 7)).strftime("%Y-%m-%d")
    cutoff = datetime.date.today() - datetime.timedelta(days=365 * 5)

    def _group_series(indicators):
        zs = []
        for sid, calc, direction in indicators:
            s = _fetch_fred_series(sid, start)
            if s is None:
                continue
            yoy = s.pct_change(12) * 100 if calc == "pct" else s.diff(12)
            z = _z_score_series(yoy) * direction
            zs.append(z)
        if not zs:
            return None
        combined = sum(zs) / len(zs)
        return combined[combined.index >= pd.Timestamp(cutoff)]

    demand_s = _group_series(cfg["demand"])
    supply_s = _group_series(cfg["supply"])

    # Align on common index
    if demand_s is not None and supply_s is not None:
        idx = demand_s.index.intersection(supply_s.index)
        demand_s = demand_s.loc[idx]
        supply_s = supply_s.loc[idx]
        gap_s    = demand_s - supply_s
    elif demand_s is not None:
        gap_s    = demand_s
        supply_s = pd.Series(dtype=float)
    else:
        return {"labels": [], "demand": [], "supply": [], "gap": []}

    def _to_list(s):
        return [round(v, 2) if pd.notna(v) else None for v in s]

    labels = [ts.strftime("%Y-%m") for ts in demand_s.index]
    return {
        "labels":  labels,
        "demand":  _to_list(demand_s),
        "supply":  _to_list(supply_s) if len(supply_s) else [],
        "gap":     _to_list(gap_s),
        "name":    cfg["name"],
        "name_en": cfg["name_en"],
        "track":   "FRED",
    }


def _build_etf_trend(cfg: dict) -> dict:
    """Return 5-year monthly momentum Z-score series for ETF sector."""
    ticker = cfg["etf"]
    start  = (datetime.date.today() - datetime.timedelta(days=365 * 7)).strftime("%Y-%m-%d")
    cutoff = datetime.date.today() - datetime.timedelta(days=365 * 5)

    s = _fetch_etf_monthly(ticker, start)
    if s is None:
        return {"labels": [], "momentum": [], "name": cfg["name"],
                "name_en": cfg["name_en"], "track": "ETF", "etf": ticker}

    yoy = s.pct_change(12) * 100
    z   = _z_score_series(yoy)
    # Remove tz info if present (yfinance returns tz-aware index)
    if z.index.tz is not None:
        z.index = z.index.tz_localize(None)
    z   = z[z.index >= pd.Timestamp(cutoff)].dropna()

    labels   = [ts.strftime("%Y-%m") for ts in z.index]
    momentum = [round(v, 2) if pd.notna(v) else None for v in z]
    return {
        "labels":   labels,
        "momentum": momentum,
        "name":     cfg["name"],
        "name_en":  cfg["name_en"],
        "track":    "ETF",
        "etf":      ticker,
    }


# ── Endpoints ──────────────────────────────────────────────────────────────────

class QuickAIRequest(BaseModel):
    prompt: str
    max_tokens: int = 200

@router.post("/ai/quick")
async def sector_ai_quick(req: QuickAIRequest):
    """Lightweight AI interpretation for trend charts."""
    try:
        result = ask_ai(req.prompt, system_msg="你是簡潔的宏觀產業分析師，用繁體中文回答，60字以內。")
        return {"result": result}
    except Exception as e:
        return {"result": f"AI 暫時無法回應：{str(e)[:50]}"}

@router.get("/snapshot")
async def sector_snapshot(refresh: bool = False):
    """12-sector supply-demand snapshot. Cached 6h."""
    if not refresh:
        cached = market_cache.get(CACHE_KEY)
        if cached:
            return cached

    result = _build_snapshot()
    market_cache.set(CACHE_KEY, result, ttl=CACHE_TTL)
    return result


@router.get("/trend/{sector_id}")
async def sector_trend(sector_id: str):
    """
    5-year monthly time series for one sector.
    FRED: demand_z / supply_z / gap per month.
    ETF:  momentum Z-score per month.
    Cached 6h per sector.
    """
    cache_key = f"sector_trend_{sector_id}"
    cached = market_cache.get(cache_key)
    if cached:
        return cached

    if sector_id in FRED_SECTORS:
        try:
            data = _build_fred_trend(sector_id)
        except Exception as e:
            data = {"error": str(e), "labels": [], "demand": [], "supply": [], "gap": []}
    else:
        etf_cfg = next((c for c in ETF_SECTORS if c["id"] == sector_id), None)
        if etf_cfg is None:
            return {"error": f"Unknown sector: {sector_id}"}
        try:
            data = _build_etf_trend(etf_cfg)
        except Exception as e:
            data = {"error": str(e), "labels": [], "momentum": []}

    market_cache.set(cache_key, data, ttl=CACHE_TTL)
    return data


# ── Rotation recommendation ───────────────────────────────────────────────────

import json as _json
import re as _re

ROTATION_CACHE_KEY = "sector_rotation"
ROTATION_TTL = 6 * 3600

def _build_rotation_prompt(sectors: list, l3_regimes: list) -> str:
    # Sector score summary
    sector_lines = []
    for s in sectors:
        if s["track"] == "FRED":
            score_str = f"需求={s['demand_score']}, 供給={s['supply_score']}, 缺口={s['gap']}"
        else:
            score_str = f"動能Z={s['momentum_score']}, YoY={s['yoy_pct']}%"
        sector_lines.append(f"  {s['name']}({s['name_en']}): {score_str} [{s['status_label']}]")

    # L3 regime summary
    if l3_regimes:
        regime_str = "、".join(
            f"{r.get('name','—')}({r.get('confidence','?')}%)"
            for r in l3_regimes[:3]
        )
    else:
        regime_str = "無法取得L3行情資料"

    # Count positive vs negative momentum sectors
    pos_sectors = [s["name"] for s in sectors if (
        (s.get("gap") or 0) > 0.5 or (s.get("momentum_score") or 0) > 0.5)]
    neg_sectors = [s["name"] for s in sectors if (
        (s.get("gap") or 0) < -0.5 or (s.get("momentum_score") or 0) < -0.5)]

    return f"""你是宏觀產業研究員。根據以下系統資料，給出一個整體市場訊號（進攻/均衡/防禦）。

當前L3宏觀行情機制：{regime_str}

產業供需/動能概況（Z-score，正=強勢，負=弱勢）：
{chr(10).join(sector_lines)}
  → 動能偏強產業：{', '.join(pos_sectors) or '無'}
  → 動能偏弱產業：{', '.join(neg_sectors) or '無'}

請綜合L3行情機制、產業供需廣度（強勢/弱勢產業比例），輸出嚴格JSON（不要其他文字）：
{{
  "signal":     "進攻" 或 "均衡" 或 "防禦",
  "conviction": 整數0-100（對此訊號的把握度）,
  "headline":   "（20字以內，一句話點明當前市場核心特徵）",
  "rationale":  "（100字以內，說明：L3機制導向 + 產業廣度如何支撐此訊號）",
  "watch":      "（30字以內，若此訊號轉向，最可能的觸發因素）"
}}

判斷依據：
- L3行情機制是主要錨點（成長→進攻，衰退/防禦→防禦，過渡期→均衡）
- 產業廣度為輔助驗證（強勢產業 > 弱勢產業且L3正向 → 加強進攻信號）
- 若L3和廣度方向一致，conviction較高；若出現分歧，conviction較低且訊號傾向均衡"""


@router.get("/rotation")
async def sector_rotation(refresh: bool = False):
    """
    AI-generated sector rotation recommendation.
    Combines 12-sector supply-demand scores + L3 regime → Overweight/Neutral/Underweight.
    Cached 6h.
    """
    if not refresh:
        cached = market_cache.get(ROTATION_CACHE_KEY)
        if cached:
            return cached

    # Get snapshot (use cache if available, else build)
    snapshot = market_cache.get(CACHE_KEY) or _build_snapshot()
    sectors  = snapshot.get("sectors", [])

    # Get L3 regimes from HF analysis cache (non-blocking)
    l3_regimes = []
    try:
        hf = market_cache.get("hf_analysis_v4")
        if hf:
            l3_regimes = hf.get("layer3", {}).get("regimes", [])
    except Exception:
        pass

    # Build AI prompt
    prompt = _build_rotation_prompt(sectors, l3_regimes)

    try:
        raw = ask_ai(prompt, system_msg="你是宏觀產業研究員，只輸出JSON。")
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            parts = cleaned.split("```")
            cleaned = parts[1] if len(parts) > 1 else cleaned
            if cleaned.startswith("json"):
                cleaned = cleaned[4:]
        m = _re.search(r'\{.*\}', cleaned, _re.DOTALL)
        parsed = _json.loads(m.group()) if m else {}
    except Exception:
        parsed = {}

    result = {
        "signal":      parsed.get("signal",     "均衡"),
        "conviction":  parsed.get("conviction", 50),
        "headline":    parsed.get("headline",   ""),
        "rationale":   parsed.get("rationale",  "AI 分析暫不可用"),
        "watch":       parsed.get("watch",      ""),
        "l3_regimes":  [r.get("name", "") for r in l3_regimes[:3]],
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
    }

    market_cache.set(ROTATION_CACHE_KEY, result, ttl=ROTATION_TTL)
    return result
