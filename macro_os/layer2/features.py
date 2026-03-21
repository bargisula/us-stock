"""
Layer 2 — Feature Computation
Converts raw FRED values to normalized 0–1 scores and human-readable labels.
"""
from typing import Optional


def _score(value: Optional[float], lo: float, hi: float) -> float:
    """Linear normalize value into [0, 1] clamped. lo → 0, hi → 1."""
    if value is None:
        return 0.5
    return max(0.0, min(1.0, (value - lo) / (hi - lo)))


def compute_features(raw: dict) -> dict:
    """
    Returns per-indicator scores (0=safe/low, 1=stress/high) and display labels.

    Calibration (approximate historical ranges):
      debt_gdp    : 60% (2000) → 130% (2024 peak)
      real_rate   : -1.5% (bubble) → +2.5% (tight)
      yield_curve : -1.0% (inverted) → +2.0% (steep)
      tdsp        : 10% (low) → 18% (household stress)
      hy_spread   : 200bp (tight) → 1000bp (crisis)
    """
    dg  = raw.get("debt_gdp")
    rr  = raw.get("real_rate")
    yc  = raw.get("yield_curve")
    td  = raw.get("tdsp")
    # FRED BAMLH0A0HYM2 is in % (e.g. 3.0 = 300bp) — convert to basis points
    hy_raw = raw.get("hy_spread")
    hy  = hy_raw * 100 if hy_raw is not None else None

    features = {
        # Scores — higher means more debt/bubble/deleveraging stress
        "debt_gdp_score":    _score(dg, 60, 130),
        "real_rate_score":   1.0 - _score(rr, -1.5, 2.5),   # negative real rate = bubble risk
        "yield_curve_score": 1.0 - _score(yc, -1.0, 2.0),   # inverted = recession risk
        "tdsp_score":        _score(td, 10, 18),
        "hy_spread_score":   _score(hy, 200, 1000),

        # Formatted display strings
        "debt_gdp_fmt":    f"{dg:.1f}%" if dg else "N/A",
        "real_rate_fmt":   f"{rr:+.1f}%" if rr else "N/A",
        "yield_curve_fmt": f"{yc:+.0f}bp" if yc else "N/A",
        "tdsp_fmt":        f"{td:.1f}%" if td else "N/A",
        "hy_spread_fmt":   f"{hy:.0f}bp" if hy is not None else "N/A",
    }

    # Composite stress index (0=expansion, 1=reset)
    scores = [
        features["debt_gdp_score"],
        features["real_rate_score"],
        features["yield_curve_score"],
        features["tdsp_score"],
        features["hy_spread_score"],
    ]
    features["composite_stress"] = sum(scores) / len(scores)
    return features
