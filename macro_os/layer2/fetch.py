"""
Layer 2 Debt Cycle — FRED Data Fetcher
Series used:
  GFDEGDQ188S  Federal Debt Held by Public as % GDP   (quarterly)
  DFII10       10-Year TIPS real rate                  (daily)
  T10Y2Y       10Y minus 2Y Treasury spread            (daily)
  TDSP         Household Debt Service as % Disp Income (quarterly)
  BAMLH0A0HYM2 ICE BofA US High Yield OA Spread (bps) (daily)
"""
import os
import requests
from datetime import datetime, timedelta
from typing import Optional

FRED_API_KEY = os.getenv("FRED_API_KEY")
FRED_BASE = "https://api.stlouisfed.org/fred/series/observations"

SERIES = {
    "debt_gdp":   "GFDEGDQ188S",
    "real_rate":  "DFII10",
    "yield_curve": "T10Y2Y",
    "tdsp":       "TDSP",
    "hy_spread":  "BAMLH0A0HYM2",
}


def _fetch_latest(series_id: str, lookback_days: int = 400) -> Optional[float]:
    """Return the most recent non-missing value for a FRED series."""
    if not FRED_API_KEY:
        return None
    params = {
        "series_id": series_id,
        "api_key": FRED_API_KEY,
        "file_type": "json",
        "sort_order": "desc",
        "limit": 5,
        "observation_start": (datetime.now() - timedelta(days=lookback_days)).strftime("%Y-%m-%d"),
    }
    try:
        r = requests.get(FRED_BASE, params=params, timeout=15)
        r.raise_for_status()
        for obs in r.json().get("observations", []):
            if obs["value"] not in (".", ""):
                return float(obs["value"])
    except Exception:
        pass
    return None


def fetch_layer2_raw() -> dict:
    """Fetch all L2 indicators. Returns dict with raw values (None if unavailable)."""
    raw = {key: _fetch_latest(sid) for key, sid in SERIES.items()}
    raw["fetched_at"] = datetime.now().isoformat()
    return raw
