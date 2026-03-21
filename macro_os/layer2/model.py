"""
Layer 2 — Debt Cycle State Classifier
States: Expansion → Bubble → Deleveraging → Reset

Logic:
  Uses rule-based scoring on raw indicators, following Dalio's framework.
  Each rule adds to a composite score; thresholds determine state.
"""
from typing import Optional


STATES = ["Expansion", "Bubble", "Deleveraging", "Reset"]

STATE_ZH = {
    "Expansion":    "擴張期",
    "Bubble":       "泡沫期",
    "Deleveraging": "去槓桿",
    "Reset":        "債務重組",
}

STATE_DESC = {
    "Expansion":    "債務適度擴張，利率寬鬆，信用市場健康",
    "Bubble":       "債務快速膨脹，實質利率偏低，信用仍寬鬆但風險累積",
    "Deleveraging": "信用收緊，HY Spread 擴張，債務服務壓力上升",
    "Reset":        "強制去槓桿，資產拋售，債務重組壓力極高",
}


def classify_state(raw: dict) -> dict:
    """
    Classify L2 state from raw indicator values.
    Returns state name, confidence (%), score, and per-rule breakdown.
    """
    dg  = raw.get("debt_gdp",  100.0)
    rr  = raw.get("real_rate",  0.0)
    yc  = raw.get("yield_curve", 0.5)
    td  = raw.get("tdsp",  13.0)
    # FRED BAMLH0A0HYM2 is in % — convert to bp for threshold comparisons
    hy_raw = raw.get("hy_spread", 4.0)
    hy  = (hy_raw * 100) if hy_raw is not None else 400.0

    score = 0
    breakdown = []

    # --- Debt / GDP ---
    if dg is not None:
        if dg > 120:
            score += 2; breakdown.append("Debt/GDP 極高(>120%)+2")
        elif dg > 100:
            score += 1; breakdown.append("Debt/GDP 偏高(>100%)+1")

    # --- Real Rate ---
    if rr is not None:
        if rr < -0.5:
            score += 1; breakdown.append("實質利率為負(<-0.5%)+1")
        elif rr > 1.5:
            score += 2; breakdown.append("實質利率偏高(>1.5%)+2 去槓桿壓力")

    # --- Yield Curve ---
    if yc is not None:
        if yc < 0:
            score += 2; breakdown.append("殖利率曲線倒掛+2")
        elif yc < 0.3:
            score += 1; breakdown.append("殖利率曲線平坦+1")

    # --- TDSP ---
    if td is not None:
        if td > 16:
            score += 2; breakdown.append("TDSP 偏高(>16%)+2")
        elif td > 14:
            score += 1; breakdown.append("TDSP 偏高(>14%)+1")

    # --- HY Spread ---
    if hy is not None:
        if hy > 700:
            score += 3; breakdown.append("HY Spread 危機水位(>700bp)+3")
        elif hy > 500:
            score += 2; breakdown.append("HY Spread 高(>500bp)+2")
        elif hy > 380:
            score += 1; breakdown.append("HY Spread 偏高(>380bp)+1")

    MAX_SCORE = 12

    # Classify
    if score <= 2:
        state, base_conf = "Expansion", 70
    elif score <= 5:
        state, base_conf = "Bubble", 65
    elif score <= 8:
        state, base_conf = "Deleveraging", 65
    else:
        state, base_conf = "Reset", 60

    confidence = min(95, base_conf + score * 3)

    # Continuous position in state space (0=Expansion, 1=Reset)
    state_position = min(1.0, score / MAX_SCORE)

    return {
        "state":          state,
        "state_zh":       STATE_ZH[state],
        "state_desc":     STATE_DESC[state],
        "all_states":     STATES,
        "confidence":     confidence,
        "score":          score,
        "max_score":      MAX_SCORE,
        "state_position": state_position,
        "breakdown":      breakdown,
    }
