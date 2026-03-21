"""
Crisis Radar — FastAPI Router
Endpoints:
  GET /crisis/status   — Composite crisis score + layer breakdown + baseline delta
                         Cache 2h; ?refresh=true to force update
"""
from datetime import datetime
from fastapi import APIRouter, Query
from utils.cache import market_cache

from macro_os.crisis.fetch import fetch_crisis_raw
from macro_os.crisis.score import compute_scores
from macro_os.llm.explainer import generate_crisis_assessment

router = APIRouter(prefix="/crisis", tags=["crisis"])

CACHE_KEY = "crisis_status"
CACHE_TTL = 7200  # 2 hours


@router.get("/status")
async def crisis_status(refresh: bool = Query(False)):
    if not refresh:
        cached = market_cache.get(CACHE_KEY)
        if cached:
            return cached

    raw    = fetch_crisis_raw()
    scores = compute_scores(raw)

    # Groq LLM assessment (non-fatal: fallback to empty string)
    try:
        llm_text = generate_crisis_assessment(scores)
    except Exception:
        llm_text = ""

    result = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "data_sources": "FRED (T10Y3M · T10Y2Y · STLFSI4 · BAMLH0A0HYM2 · BAMLC0A0CM · RECPROUSM156N · UNRATE · ICSA · GFDEGDQ188S · TDSP · CSUSHPINSA · HDTGPDUSQ163N) · yfinance (SPY P/E)",
        "phase": "phase2",
        "llm_assessment": llm_text,
        **scores,
    }
    market_cache.set(CACHE_KEY, result, ttl=CACHE_TTL)
    return result
