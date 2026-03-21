"""
Dalio Macro System — Historical Data Fetcher
Returns 24-month time series for sparkline charts.
"""
import os
import requests
from datetime import datetime, timedelta
from typing import Optional

FRED_API_KEY = os.getenv("FRED_API_KEY")
FRED_BASE = "https://api.stlouisfed.org/fred/series/observations"

# Series config: (series_id, units, lookback_days)
_L2_SERIES = {
    "real_rate":   ("DFII10",        "lin", 760),
    "yield_curve": ("T10Y2Y",        "lin", 760),
    "hy_spread":   ("BAMLH0A0HYM2",  "lin", 760),
    "debt_gdp":    ("GFDEGDQ188S",   "lin", 760),
}

_L3_SERIES = {
    "cpi":      ("CPIAUCSL",       "pc1", 760),
    "core_pce": ("PCEPILFE",       "pc1", 760),
    "ahe":      ("CES0500000003",  "pc1", 760),
    "indpro":   ("INDPRO",         "pc1", 760),
    "nfci":     ("NFCI",           "lin", 760),
}


def _fetch_series(series_id: str, units: str, lookback_days: int) -> list:
    """Fetch historical observations as list of {date, value} dicts."""
    if not FRED_API_KEY:
        return []
    params = {
        "series_id":         series_id,
        "api_key":           FRED_API_KEY,
        "file_type":         "json",
        "sort_order":        "asc",
        "limit":             500,
        "units":             units,
        "observation_start": (datetime.now() - timedelta(days=lookback_days)).strftime("%Y-%m-%d"),
        "frequency":         "m",   # collapse to monthly
        "aggregation_method": "eop", # end-of-period
    }
    try:
        r = requests.get(FRED_BASE, params=params, timeout=20)
        r.raise_for_status()
        result = []
        for obs in r.json().get("observations", []):
            if obs["value"] not in (".", ""):
                result.append({"date": obs["date"], "value": round(float(obs["value"]), 4)})
        return result
    except Exception:
        return []


def fetch_history() -> dict:
    """Fetch 24-month history for all L2 and L3 indicators."""
    out = {}
    for key, (sid, units, lb) in _L2_SERIES.items():
        out[key] = _fetch_series(sid, units, lb)
    for key, (sid, units, lb) in _L3_SERIES.items():
        out[key] = _fetch_series(sid, units, lb)
    # Scale hy_spread from % to bp for consistency with live display
    for item in out.get("hy_spread", []):
        item["value"] = round(item["value"] * 100, 1)
    return out
