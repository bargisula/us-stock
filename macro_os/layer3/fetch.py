"""
Layer 3 — Macro Engine FRED Data Fetcher
Series used:
  INDPRO       Industrial Production Index YoY%  (monthly)
  CPIAUCSL     CPI All Urban YoY%                 (monthly, units=pc1)
  PCEPILFE     Core PCE YoY%                      (monthly, units=pc1)
  CES0500000003 Avg Hourly Earnings YoY%          (monthly, units=pc1)
  NFCI         Chicago Fed Financial Cond Index   (weekly)
"""
import os
import requests
from datetime import datetime, timedelta
from typing import Optional

FRED_API_KEY = os.getenv("FRED_API_KEY")
FRED_BASE = "https://api.stlouisfed.org/fred/series/observations"


def _fetch_latest(series_id: str, lookback_days: int = 500, units: str = "lin") -> Optional[float]:
    """Return the most recent non-missing value for a FRED series."""
    if not FRED_API_KEY:
        return None
    params = {
        "series_id":         series_id,
        "api_key":           FRED_API_KEY,
        "file_type":         "json",
        "sort_order":        "desc",
        "limit":             10,
        "units":             units,
        "observation_start": (datetime.now() - timedelta(days=lookback_days)).strftime("%Y-%m-%d"),
    }
    try:
        r = requests.get(FRED_BASE, params=params, timeout=15)
        r.raise_for_status()
        for obs in r.json().get("observations", []):
            if obs["value"] not in (".", ""):
                return round(float(obs["value"]), 4)
    except Exception:
        pass
    return None


def fetch_layer3_raw() -> dict:
    """Fetch all L3 indicators. Returns dict with raw values (None if unavailable)."""
    raw = {
        # Industrial Production Index YoY% (proxy for manufacturing growth)
        "indpro":   _fetch_latest("INDPRO",        lookback_days=600, units="pc1"),
        # CPI YoY%
        "cpi":      _fetch_latest("CPIAUCSL",      lookback_days=600, units="pc1"),
        # Core PCE YoY%
        "core_pce": _fetch_latest("PCEPILFE",      lookback_days=600, units="pc1"),
        # Average Hourly Earnings YoY%
        "ahe":      _fetch_latest("CES0500000003", lookback_days=600, units="pc1"),
        # Chicago Fed National Financial Conditions Index
        "nfci":     _fetch_latest("NFCI",          lookback_days=200),
    }
    raw["fetched_at"] = datetime.now().isoformat()
    return raw
