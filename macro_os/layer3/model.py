"""
Layer 3 — Macro Engine State Classifier
States: Goldilocks → Overheat → Stagflation → Recession
"""

STATES = ["Goldilocks", "Overheat", "Stagflation", "Recession"]

STATE_ZH = {
    "Goldilocks":  "理想成長",
    "Overheat":    "過熱",
    "Stagflation": "停滯通膨",
    "Recession":   "衰退",
}

STATE_DESC = {
    "Goldilocks":  "成長穩健，通脹溫和，最有利於風險資產",
    "Overheat":    "成長強勁但通脹偏高，央行面臨升息壓力",
    "Stagflation": "成長放緩但通脹黏性，最惡劣的宏觀環境",
    "Recession":   "成長萎縮，通脹回落，信用收縮壓力大",
}


def classify_state(raw: dict) -> dict:
    indpro = raw.get("indpro")
    cpi    = raw.get("cpi")
    pce    = raw.get("core_pce")
    ahe    = raw.get("ahe")
    nfci   = raw.get("nfci")

    growth_score    = 0
    inflation_score = 0
    breakdown       = []

    # --- Growth ---
    if indpro is not None:
        if indpro < -3:
            growth_score -= 2; breakdown.append(f"工業生產深度萎縮({indpro:+.1f}%)-2 成長")
        elif indpro < 0:
            growth_score -= 1; breakdown.append(f"工業生產收縮({indpro:+.1f}%)-1 成長")
        elif indpro > 3:
            growth_score += 2; breakdown.append(f"工業生產強勁擴張({indpro:+.1f}%)+2 成長")
        elif indpro > 0:
            growth_score += 1; breakdown.append(f"工業生產溫和成長({indpro:+.1f}%)+1 成長")

    if nfci is not None:
        if nfci > 0.3:
            growth_score -= 2; breakdown.append(f"NFCI 金融條件偏緊({nfci:+.2f})-2 成長")
        elif nfci > 0:
            growth_score -= 1; breakdown.append(f"NFCI 輕微收緊({nfci:+.2f})-1 成長")
        elif nfci < -0.3:
            growth_score += 1; breakdown.append(f"NFCI 金融條件寬鬆({nfci:+.2f})+1 成長")

    # --- Inflation ---
    if cpi is not None:
        if cpi > 4.0:
            inflation_score += 3; breakdown.append(f"CPI 嚴重偏高({cpi:.1f}%)+3 通膨")
        elif cpi > 3.0:
            inflation_score += 2; breakdown.append(f"CPI 偏高({cpi:.1f}%)+2 通膨")
        elif cpi > 2.0:
            inflation_score += 1; breakdown.append(f"CPI 溫和({cpi:.1f}%)+1 通膨")

    if pce is not None:
        if pce > 3.5:
            inflation_score += 3; breakdown.append(f"Core PCE 嚴重偏高({pce:.1f}%)+3 通膨")
        elif pce > 2.5:
            inflation_score += 2; breakdown.append(f"Core PCE 偏高({pce:.1f}%)+2 通膨")
        elif pce > 2.0:
            inflation_score += 1; breakdown.append(f"Core PCE 微超目標({pce:.1f}%)+1 通膨")

    if ahe is not None:
        if ahe > 5.0:
            inflation_score += 2; breakdown.append(f"AHE 薪資通膨偏高({ahe:.1f}%)+2 通膨")
        elif ahe > 4.0:
            inflation_score += 1; breakdown.append(f"AHE 薪資偏高({ahe:.1f}%)+1 通膨")

    MAX_GROWTH    = 3
    MAX_INFLATION = 8

    growth_norm    = max(-1.0, min(1.0, growth_score    / MAX_GROWTH))
    inflation_norm = max( 0.0, min(1.0, inflation_score / MAX_INFLATION))

    high_growth    = growth_norm >= 0
    high_inflation = inflation_norm > 0.35

    if high_growth and not high_inflation:
        state = "Goldilocks"
    elif high_growth and high_inflation:
        state = "Overheat"
    elif not high_growth and high_inflation:
        state = "Stagflation"
    else:
        state = "Recession"

    confidence = min(92, int(60 + (abs(growth_norm) + abs(inflation_norm - 0.35)) * 35))

    return {
        "state":              state,
        "state_zh":           STATE_ZH[state],
        "state_desc":         STATE_DESC[state],
        "all_states":         STATES,
        "confidence":         confidence,
        "growth_score":       growth_score,
        "inflation_score":    inflation_score,
        "growth_position":    max(0.0, min(1.0, (growth_norm + 1) / 2)),
        "inflation_position": inflation_norm,
        "breakdown":          breakdown,
    }
