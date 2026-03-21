"""
Layer 3 — Macro Engine Feature Computation

Growth axis (0=recession, 1=overheating):
  INDPRO YoY  : -5% (recession) → +5% (strong growth)
  NFCI        : +0.5 (tight) → -0.5 (loose)  [inverted]

Inflation axis (0=deflation, 1=overheating):
  CPI YoY     : 0% → 5%
  Core PCE YoY: 0% → 4%
  AHE YoY     : 2% → 6%
"""
from typing import Optional


def _score(value: Optional[float], lo: float, hi: float) -> float:
    if value is None:
        return 0.5
    return max(0.0, min(1.0, (value - lo) / (hi - lo)))


def compute_features(raw: dict) -> dict:
    indpro = raw.get("indpro")
    cpi    = raw.get("cpi")
    pce    = raw.get("core_pce")
    ahe    = raw.get("ahe")
    nfci   = raw.get("nfci")

    features = {
        # Growth scores (0=contraction, 1=overheating)
        "indpro_score": _score(indpro, -5, 5),
        "nfci_score":   1.0 - _score(nfci, -0.5, 0.5),

        # Inflation scores (0=low, 1=high)
        "cpi_score":    _score(cpi, 0, 5),
        "pce_score":    _score(pce, 0, 4),
        "ahe_score":    _score(ahe, 2, 6),

        # Display strings
        "indpro_fmt":   f"{indpro:+.1f}%" if indpro is not None else "N/A",
        "cpi_fmt":      f"{cpi:+.1f}%"    if cpi    is not None else "N/A",
        "core_pce_fmt": f"{pce:+.1f}%"    if pce    is not None else "N/A",
        "ahe_fmt":      f"{ahe:+.1f}%"    if ahe    is not None else "N/A",
        "nfci_fmt":     f"{nfci:+.2f}"    if nfci   is not None else "N/A",
    }

    growth_scores    = [features["indpro_score"], features["nfci_score"]]
    inflation_scores = [features["cpi_score"], features["pce_score"], features["ahe_score"]]

    features["growth_score"]    = sum(growth_scores)    / len(growth_scores)
    features["inflation_score"] = sum(inflation_scores) / len(inflation_scores)

    return features
