"""
Layer 1 World Order — State Classifier

Inputs : fetch_layer1_raw() output dict
Outputs: {state, state_zh, confidence, score, indicators, note}

Scoring approach (each sub-indicator → 0–100, higher = more geopolitical stress):
  gdelt_conflict  : conflict_score  (0–100, already normalized in fetch.py)
  gdelt_tone      : tone_score      (0–100)
  gdelt_us_chn    : us_chn_ratio * 2   (capped 100, 0–50% ratio → 0–100)
  vix_score       : VIX mapped  ≤12→0 … ≥45→100
  usdcnh_score    : |usdcnh_trend| * 10, capped 100 (sharp move = tension)

Composite geo_score = weighted mean of available sub-indicators
  weights: gdelt_conflict 0.30, gdelt_tone 0.20, gdelt_us_chn 0.15,
           vix 0.20, usdcnh 0.15

State thresholds (geo_score):
  ≥ 65  →  Conflict   衝突升溫
  ≥ 38  →  Transition 過渡警示
  <  38  →  Stable     穩定
"""

from typing import Optional


# ── Scoring helpers ──────────────────────────────────────────────────────────

def _score_vix(vix: Optional[float]) -> Optional[float]:
    """Map VIX level to 0–100 stress score."""
    if vix is None:
        return None
    # VIX ≤12 → 0, VIX ≥45 → 100 (linear)
    return max(0.0, min(100.0, (vix - 12.0) / (45.0 - 12.0) * 100.0))


def _score_usdcnh(trend: Optional[float]) -> Optional[float]:
    """
    Map USD/CNH 30-day trend to 0–100 stress score.
    Uses absolute value — both sharp appreciation and depreciation signal tension.
    ±10% → 100 (extreme), 0% → 0.
    """
    if trend is None:
        return None
    return max(0.0, min(100.0, abs(trend) * 10.0))


def _score_us_chn_ratio(ratio: Optional[float]) -> Optional[float]:
    """
    us_chn_ratio is already a percentage (0–100) of conflict events that are US↔CHN.
    Scale: 50% ratio → 100 stress score.
    """
    if ratio is None:
        return None
    return max(0.0, min(100.0, ratio * 2.0))


# ── Weighted composite ────────────────────────────────────────────────────────

_WEIGHTS = {
    "gdelt_conflict": 0.30,
    "gdelt_tone":     0.20,
    "gdelt_us_chn":   0.15,
    "vix":            0.20,
    "usdcnh":         0.15,
}


def _weighted_composite(scores: dict) -> float:
    """Compute weighted composite from available sub-scores (skip missing)."""
    total_w = 0.0
    total_s = 0.0
    for key, w in _WEIGHTS.items():
        v = scores.get(key)
        if v is not None:
            total_w += w
            total_s += v * w
    if total_w == 0:
        return 50.0  # neutral fallback
    return round(total_s / total_w, 1)


# ── State classifier ──────────────────────────────────────────────────────────

def _classify_state(geo_score: float) -> tuple[str, str]:
    if geo_score >= 65:
        return "Conflict",   "衝突升溫"
    if geo_score >= 38:
        return "Transition", "過渡警示"
    return "Stable", "穩定"


def _confidence(geo_score: float, n_available: int, scores: dict) -> int:
    """
    Confidence 0–100.
    - Base: each of 5 indicators contributes 18% → max 90% (never 100% — model is always uncertain)
    - Near threshold boundaries (±8 of 38 or 65) → −15%
    - High spread among indicators (divergent signals) → −10%
    """
    base = min(90, n_available * 18)   # 5 indicators → 90%, 4 → 72%, 3 → 54%
    # Near thresholds (38±8 or 65±8) → reduce confidence
    if 30 <= geo_score <= 46 or 57 <= geo_score <= 73:
        base = int(base * 0.85)
    # Divergent signals (spread > 55) → reduce confidence
    available = [v for v in scores.values() if v is not None]
    if len(available) >= 3:
        spread = max(available) - min(available)
        if spread > 55:
            base = int(base * 0.88)
    return max(10, base)


# ── Main entry point ──────────────────────────────────────────────────────────

def classify_state(raw: dict) -> dict:
    """
    Takes the output of fetch_layer1_raw() and returns a classification dict.

    Returns:
      state       : "Stable" | "Transition" | "Conflict"
      state_zh    : str (Chinese label)
      confidence  : int 0–100
      geo_score   : float 0–100 (composite geopolitical stress)
      indicators  : dict of individual scored sub-indicators
      note        : str (human-readable summary)
      data_ok     : bool (False if no data at all)
    """
    gdelt       = raw.get("gdelt") or {}
    vix_raw     = raw.get("vix")
    usdcnh_raw  = raw.get("usdcnh_trend")

    gdelt_ok    = gdelt.get("gdelt_ok", False)

    # Sub-scores
    gc  = float(gdelt["conflict_score"]) if gdelt_ok else None
    gt  = float(gdelt["tone_score"])     if gdelt_ok else None
    guc = _score_us_chn_ratio(float(gdelt["us_chn_ratio"]) if gdelt_ok else None)
    vs  = _score_vix(vix_raw)
    us  = _score_usdcnh(usdcnh_raw)

    scores = {
        "gdelt_conflict": gc,
        "gdelt_tone":     gt,
        "gdelt_us_chn":   guc,
        "vix":            vs,
        "usdcnh":         us,
    }

    n_available = sum(1 for v in scores.values() if v is not None)

    if n_available == 0:
        return {
            "state":      "Stable",
            "state_zh":   "穩定",
            "confidence": 0,
            "geo_score":  50.0,
            "indicators": scores,
            "note":       "所有資料源不可用，顯示預設值",
            "data_ok":    False,
        }

    geo_score           = _weighted_composite(scores)
    state, state_zh     = _classify_state(geo_score)
    confidence          = _confidence(geo_score, n_available, scores)

    # Build note
    parts = []
    if gdelt_ok:
        days = gdelt.get("days_fetched", 0)
        ev   = gdelt.get("event_count", 0)
        parts.append(f"GDELT 7日衝突事件 {ev} 件（{days}天）")
    if vix_raw is not None:
        parts.append(f"VIX {vix_raw:.1f}")
    if usdcnh_raw is not None:
        sign = "+" if usdcnh_raw >= 0 else ""
        parts.append(f"USD/CNH 30日 {sign}{usdcnh_raw:.2f}%")
    note = "  ·  ".join(parts) if parts else "資料有限"

    return {
        "state":      state,
        "state_zh":   state_zh,
        "confidence": confidence,
        "geo_score":  geo_score,
        "indicators": {
            "gdelt_conflict_score": gc,
            "gdelt_tone_score":     gt,
            "gdelt_us_chn_score":   guc,
            "vix_score":            vs,
            "usdcnh_score":         us,
            "vix_raw":              vix_raw,
            "usdcnh_trend_raw":     usdcnh_raw,
        },
        "note":    note,
        "data_ok": True,
    }
