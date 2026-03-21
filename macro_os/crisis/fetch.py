"""
Crisis Radar — FRED Data Fetcher
Fetches current values AND 30-day-ago values for baseline comparison.

All vulnerability indicators now real:
  GFDEGDQ188S   Federal debt/GDP (quarterly)
  TDSP          Household debt service ratio (quarterly)
  CSUSHPINSA    Case-Shiller HPI YoY (monthly)
  CRDQUSAPABIS  BIS private credit/GDP (quarterly) → credit gap vs trend
  SP TTM PE     S&P 500 trailing PE via yfinance
"""
import os
import requests
try:
    import yfinance as yf
    _YF_OK = True
except ImportError:
    _YF_OK = False
from datetime import datetime, timedelta
from typing import Optional

FRED_API_KEY = os.getenv("FRED_API_KEY")
FRED_BASE = "https://api.stlouisfed.org/fred/series/observations"

# (series_id, lookback_days for current fetch)
CRISIS_SERIES = {
    # Trigger layer
    "t10y3m":       ("T10Y3M",        30),   # 10Y-3M spread (daily)
    "t10y2y":       ("T10Y2Y",        30),   # 10Y-2Y spread (daily)
    # Amplification layer
    "stlfsi":       ("STLFSI4",       60),   # St. Louis FSI (weekly)
    "hy_spread":    ("BAMLH0A0HYM2",  30),   # HY credit spread (daily)
    "ig_spread":    ("BAMLC0A0CM",    30),   # IG credit spread (daily)
    # Confirmation layer
    "rec_prob":     ("RECPROUSM156N", 90),   # NY Fed recession prob (monthly)
    "unrate":       ("UNRATE",        90),   # Unemployment rate (monthly)
    "icsa":         ("ICSA",          30),   # Initial jobless claims (weekly, thousands)
    # Vulnerability layer (quarterly, need longer lookback)
    "debt_gdp":       ("GFDEGDQ188S",  550),   # Federal debt/GDP
    "tdsp":           ("TDSP",         550),   # Household debt service ratio
    "house_prices":   ("CSUSHPINSA",   180),   # Case-Shiller National HPI (monthly, ~2m lag)
    "private_credit": ("HDTGPDUSQ163N", 920),   # Household debt/GDP % (quarterly, FRED)
}


def _fetch_value(series_id: str, obs_start: str, obs_end: Optional[str] = None,
                 units: Optional[str] = None) -> Optional[float]:
    """Fetch the most recent non-missing value within a date window."""
    if not FRED_API_KEY:
        return None
    params = {
        "series_id": series_id,
        "api_key": FRED_API_KEY,
        "file_type": "json",
        "sort_order": "desc",
        "limit": 10,
        "observation_start": obs_start,
    }
    if obs_end:
        params["observation_end"] = obs_end
    if units:
        params["units"] = units
    try:
        r = requests.get(FRED_BASE, params=params, timeout=15)
        r.raise_for_status()
        for obs in r.json().get("observations", []):
            if obs["value"] not in (".", ""):
                return float(obs["value"])
    except Exception:
        pass
    return None


def _count_inversion_months() -> int:
    """
    Count consecutive months (most recent first) where the daily-average
    T10Y3M was negative (yield curve inverted).
    """
    if not FRED_API_KEY:
        return 0
    start = (datetime.now() - timedelta(days=600)).strftime("%Y-%m-%d")
    params = {
        "series_id": "T10Y3M",
        "api_key": FRED_API_KEY,
        "file_type": "json",
        "sort_order": "asc",
        "observation_start": start,
        "limit": 600,
    }
    try:
        r = requests.get(FRED_BASE, params=params, timeout=15)
        r.raise_for_status()
        obs_list = [
            (o["date"][:7], float(o["value"]))
            for o in r.json().get("observations", [])
            if o["value"] not in (".", "")
        ]
        # Group by YYYY-MM, compute monthly average
        monthly: dict = {}
        for month, val in obs_list:
            monthly.setdefault(month, []).append(val)
        months = sorted(monthly.keys(), reverse=True)
        count = 0
        for m in months:
            avg = sum(monthly[m]) / len(monthly[m])
            if avg < 0:
                count += 1
            else:
                break
        return count
    except Exception:
        return 0


def _fetch_sp_ttm_pe() -> Optional[float]:
    """Fetch S&P 500 trailing 12-month P/E ratio via yfinance (SPY proxy)."""
    if not _YF_OK:
        return None
    try:
        info = yf.Ticker("SPY").info
        pe = info.get("trailingPE") or info.get("forwardPE")
        return float(pe) if pe else None
    except Exception:
        return None


def _fetch_credit_gap() -> tuple[Optional[float], Optional[float]]:
    """
    Compute household-debt-to-GDP gap using FRED HDTGPDUSQ163N.
    Gap = latest % - 8-quarter moving average (trend proxy).
    Typical range: US household debt peaked at ~98% GDP in 2007, now ~72%.
    Gap values: -5 to +15pp indicate stress level.
    Returns (current_gap, prev_gap_approx).
    """
    if not FRED_API_KEY:
        return None, None
    start = (datetime.now() - timedelta(days=3650)).strftime("%Y-%m-%d")
    params = {
        "series_id": "HDTGPDUSQ163N",
        "api_key": FRED_API_KEY,
        "file_type": "json",
        "sort_order": "asc",
        "observation_start": start,
        "limit": 50,
    }
    try:
        r = requests.get(FRED_BASE, params=params, timeout=15)
        r.raise_for_status()
        vals = [
            float(o["value"]) for o in r.json().get("observations", [])
            if o["value"] not in (".", "")
        ]
        if len(vals) < 9:
            return None, None
        trend_window = 8
        current = vals[-1]
        trend   = sum(vals[-trend_window - 1: -1]) / trend_window
        gap     = round(current - trend, 2)

        # prev gap: use value 1 quarter back vs its trend
        if len(vals) >= trend_window + 2:
            prev_current = vals[-2]
            prev_trend   = sum(vals[-trend_window - 2: -2]) / trend_window
            prev_gap     = round(prev_current - prev_trend, 2)
        else:
            prev_gap = gap
        return gap, prev_gap
    except Exception:
        return None, None


def fetch_crisis_raw() -> dict:
    """
    Returns {key: {current, prev_30d}} for each indicator.
    'prev_30d' is the value ~30 days before today for baseline comparison.
    house_prices uses units=pc1 (YoY % change) from FRED.
    """
    now = datetime.now()
    results = {}
    for key, (series_id, lookback) in CRISIS_SERIES.items():
        # Skip private_credit — handled separately below
        if key == "private_credit":
            continue
        # CSUSHPINSA: fetch YoY percent change directly
        units = "pc1" if key == "house_prices" else None

        current_start = (now - timedelta(days=lookback)).strftime("%Y-%m-%d")
        current_val = _fetch_value(series_id, obs_start=current_start, units=units)

        # 30-day-ago window: fetch value from ~30 days prior
        prev_end = (now - timedelta(days=28)).strftime("%Y-%m-%d")
        prev_start = (now - timedelta(days=lookback + 30)).strftime("%Y-%m-%d")
        prev_val = _fetch_value(series_id, obs_start=prev_start, obs_end=prev_end, units=units)

        results[key] = {"current": current_val, "prev_30d": prev_val}

    # Credit gap (computed from BIS series history)
    gap_cur, gap_prv = _fetch_credit_gap()
    results["credit_gap"] = {"current": gap_cur, "prev_30d": gap_prv}

    # S&P 500 trailing PE (yfinance, no FRED equivalent)
    sp_pe = _fetch_sp_ttm_pe()
    results["sp_pe"] = {"current": sp_pe, "prev_30d": sp_pe}   # no prev for PE

    # Count consecutive months T10Y3M was inverted (for timeline display)
    results["inversion_months"] = _count_inversion_months()
    results["fetched_at"] = now.isoformat()
    return results
