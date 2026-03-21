"""
Dalio Macro System — FastAPI Router
Endpoints:
  GET /dalio/layer1        — L1 geopolitical world order live data + state
  GET /dalio/layer2        — L2 debt cycle live data + state
  GET /dalio/layer3        — L3 macro engine live data + state
  GET /dalio/status        — Full system status (L1+L2+L3 live, Groq explanations)
  GET /dalio/history       — 24-month historical series for sparkline charts
"""
import datetime
from fastapi import APIRouter
from utils.cache import market_cache

from macro_os.layer1.fetch import fetch_layer1_raw
from macro_os.layer1.model import classify_state      as l1_classify

from macro_os.layer2.fetch    import fetch_layer2_raw
from macro_os.layer2.features import compute_features    as l2_features
from macro_os.layer2.model    import classify_state      as l2_classify

from macro_os.layer3.fetch    import fetch_layer3_raw
from macro_os.layer3.features import compute_features    as l3_features
from macro_os.layer3.model    import classify_state      as l3_classify

from macro_os.llm.explainer import generate_allocation_summary, generate_feedback_forward
from macro_os.history import fetch_history

router = APIRouter(prefix="/dalio", tags=["dalio"])


def _derive_allocation(l2_state: str, l3_state: str) -> dict:
    """
    Determine asset allocation based on L2 × L3 regime combination.
    Returns weights and Chinese labels relative to All-Weather neutral.
    """
    regime_map = {
        # (L2, L3): (eq%, bd%, cm%, ca%, gd%, regime_zh)
        ("Expansion",    "Goldilocks"):  (55, 40, 20, 10, 15, "黃金擴張"),
        ("Expansion",    "Overheat"):    (45, 25, 45, 15, 25, "擴張過熱"),
        ("Expansion",    "Stagflation"): (35, 20, 55, 25, 40, "成長停滯"),
        ("Expansion",    "Recession"):   (40, 50, 15, 20, 20, "擴張轉衰"),
        ("Bubble",       "Goldilocks"):  (40, 30, 35, 20, 30, "泡沫成長"),
        ("Bubble",       "Overheat"):    (30, 20, 55, 30, 40, "泡沫過熱"),
        ("Bubble",       "Stagflation"): (25, 15, 70, 45, 80, "高壓滯脹"),
        ("Bubble",       "Recession"):   (20, 35, 25, 50, 50, "泡沫衰退"),
        ("Deleveraging", "Goldilocks"):  (35, 45, 20, 25, 35, "去槓桿復甦"),
        ("Deleveraging", "Overheat"):    (25, 25, 50, 35, 45, "去槓桿過熱"),
        ("Deleveraging", "Stagflation"): (20, 20, 60, 50, 60, "去槓桿滯脹"),
        ("Deleveraging", "Recession"):   (15, 50, 15, 55, 40, "去槓桿衰退"),
        ("Reset",        "Goldilocks"):  (25, 45, 15, 35, 40, "重組復甦"),
        ("Reset",        "Overheat"):    (20, 25, 40, 45, 50, "重組過熱"),
        ("Reset",        "Stagflation"): (15, 15, 50, 60, 65, "重組滯脹"),
        ("Reset",        "Recession"):   (10, 55, 10, 65, 45, "重組衰退"),
    }

    neutral = {"eq": 50, "bd": 35, "cm": 25, "ca": 10, "gd": 15}

    eq, bd, cm, ca, gd, regime_zh = regime_map.get(
        (l2_state, l3_state),
        (25, 15, 70, 45, 80, "高壓滯脹")   # fallback
    )

    def label(pct, neut):
        diff = pct - neut
        if diff >= 20:    return "大幅高配"
        if diff >= 8:     return "高配"
        if diff >= -7:    return "中性"
        if diff >= -18:   return "低配"
        return "大幅低配"

    return {
        "equity_pct":         eq,  "equity_neutral":    neutral["eq"], "equity_label":    label(eq, neutral["eq"]),
        "bond_pct":           bd,  "bond_neutral":      neutral["bd"], "bond_label":      label(bd, neutral["bd"]),
        "commodity_pct":      cm,  "commodity_neutral": neutral["cm"], "commodity_label": label(cm, neutral["cm"]),
        "cash_pct":           ca,  "cash_neutral":      neutral["ca"], "cash_label":      label(ca, neutral["ca"]),
        "gold_pct":           gd,  "gold_neutral":      neutral["gd"], "gold_label":      label(gd, neutral["gd"]),
        "regime_zh":          regime_zh,
    }


@router.get("/layer1")
async def get_layer1(refresh: bool = False):
    """Live L1 geopolitical world order data (GDELT + VIX + USD/CNH)."""
    cache_key = "dalio_layer1"
    if not refresh:
        cached = market_cache.get(cache_key)
        if cached:
            return cached

    raw   = fetch_layer1_raw()
    state = l1_classify(raw)

    result = {
        "raw": raw,
        "classification": state,
        "fetched_at": datetime.datetime.now().isoformat(),
    }
    market_cache.set(cache_key, result, ttl=3600 * 24)   # 24h — geo regime changes slowly
    return result


@router.get("/layer2")
async def get_layer2():
    """Live L2 debt cycle data from FRED."""
    cache_key = "dalio_layer2"
    cached = market_cache.get(cache_key)
    if cached:
        return cached

    raw   = fetch_layer2_raw()
    feats = l2_features(raw)
    state = l2_classify(raw)

    result = {
        "raw": raw,
        "features": feats,
        "classification": state,
        "fetched_at": datetime.datetime.now().isoformat(),
    }
    market_cache.set(cache_key, result, ttl=3600 * 6)
    return result


@router.get("/layer3")
async def get_layer3():
    """Live L3 macro engine data from FRED."""
    cache_key = "dalio_layer3"
    cached = market_cache.get(cache_key)
    if cached:
        return cached

    raw   = fetch_layer3_raw()
    feats = l3_features(raw)
    state = l3_classify(raw)

    result = {
        "raw": raw,
        "features": feats,
        "classification": state,
        "fetched_at": datetime.datetime.now().isoformat(),
    }
    market_cache.set(cache_key, result, ttl=3600 * 4)
    return result


@router.get("/status")
async def get_dalio_status(refresh: bool = False):
    """
    Full Dalio system status with Groq-generated explanations.
    Set ?refresh=true to bypass cache and regenerate explanations.
    """
    cache_key = "dalio_status_full"
    if not refresh:
        cached = market_cache.get(cache_key)
        if cached:
            return cached

    # --- Layer 2 live data ---
    l2_raw   = fetch_layer2_raw()
    l2_feats = l2_features(l2_raw)
    l2_state = l2_classify(l2_raw)

    l2_display = {
        "debt_gdp_fmt":    l2_feats["debt_gdp_fmt"],
        "real_rate_fmt":   l2_feats["real_rate_fmt"],
        "yield_curve_fmt": l2_feats["yield_curve_fmt"],
        "tdsp_fmt":        l2_feats["tdsp_fmt"],
        "hy_spread_fmt":   l2_feats["hy_spread_fmt"],
    }

    # --- Layer 3 live data ---
    l3_raw   = fetch_layer3_raw()
    l3_feats = l3_features(l3_raw)
    l3_state = l3_classify(l3_raw)

    l3_display = {
        "indpro_fmt":   l3_feats["indpro_fmt"],
        "cpi_fmt":      l3_feats["cpi_fmt"],
        "core_pce_fmt": l3_feats["core_pce_fmt"],
        "ahe_fmt":      l3_feats["ahe_fmt"],
        "nfci_fmt":     l3_feats["nfci_fmt"],
    }

    # --- Dynamic allocation based on live states ---
    alloc = _derive_allocation(l2_state["state"], l3_state["state"])
    regime_zh = alloc.pop("regime_zh")

    # --- Layer 1 live data (24h cache inside get_layer1, fetch directly here) ---
    l1_raw   = fetch_layer1_raw()
    l1_state = l1_classify(l1_raw)

    # --- Build regime context for LLM ---
    regime_context = {
        "layer1_state": l1_state["state"],
        "layer2_state": l2_state["state"],
        "layer3_state": l3_state["state"],
        "regime":       regime_zh,
        "allocation":   alloc,
        "layer2_raw":   l2_display,
        "layer3_raw":   l3_display,
    }

    # --- Groq explanations ---
    alloc_summary  = generate_allocation_summary(regime_context)
    feedback_texts = generate_feedback_forward(regime_context)

    result = {
        "date":      datetime.datetime.now().strftime("%Y-%m"),
        "regime":    regime_zh,
        "confidence": min(90, (l1_state["confidence"] + l2_state["confidence"] + l3_state["confidence"]) // 3),
        "layer1":    l1_state,
        "layer2": {
            **l2_state,
            "indicators":     l2_display,
            "state_position": l2_state["state_position"],
        },
        "layer3": {
            **l3_state,
            "indicators":         l3_display,
            "growth_position":    l3_state["growth_position"],
            "inflation_position": l3_state["inflation_position"],
        },
        "allocation": alloc,
        "groq": {
            "allocation_summary": alloc_summary,
            "feedback_l3_to_l2":  feedback_texts["l3_to_l2"],
            "feedback_l3_to_l1":  feedback_texts["l3_to_l1_trigger"],
        },
        "fetched_at": datetime.datetime.now().isoformat(),
    }

    market_cache.set(cache_key, result, ttl=3600 * 4)
    return result


@router.get("/history")
async def get_dalio_history(refresh: bool = False):
    """24-month historical series for sparkline charts. Cached 12 hours."""
    cache_key = "dalio_history"
    if not refresh:
        cached = market_cache.get(cache_key)
        if cached:
            return cached

    data = fetch_history()
    result = {"series": data, "fetched_at": datetime.datetime.now().isoformat()}
    market_cache.set(cache_key, result, ttl=3600 * 12)
    return result
