"""
Layer 1 World Order — Data Fetcher

Strategy:
  GDELT v2 (7-day rolling, one snapshot per day at 18:00 UTC)
    - Filter: QuadClass=4 (material conflict), key geopolitical actors
    - Top 100 events per day by NumMentions
    - 7-day weighted aggregate → conflict_score, us_chn_ratio, tone_score
  yfinance
    - VIX (^VIX)  — market fear / uncertainty proxy
    - USD/CNH 30-day trend — US-China financial tension proxy

Cache: 24 hours (geopolitical regime changes in months, not hours)
"""
import io
import json
import pathlib
import zipfile
import requests
from datetime import datetime, timedelta, timezone
from typing import Optional

# ── Disk cache (survives server restarts) ────────────────────────────────────

_CACHE_DIR  = pathlib.Path(__file__).parent / "cache"
_CACHE_FILE = _CACHE_DIR / "gdelt_7day.json"
_CACHE_TTL  = 24 * 3600   # seconds


def _load_disk_cache() -> "Optional[dict]":
    try:
        if not _CACHE_FILE.exists():
            return None
        age = (datetime.now(timezone.utc) - datetime.fromtimestamp(
            _CACHE_FILE.stat().st_mtime, tz=timezone.utc
        )).total_seconds()
        if age < _CACHE_TTL:
            return json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return None


def _save_disk_cache(data: dict) -> None:
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _CACHE_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass

try:
    import pandas as pd
    _PD_OK = True
except ImportError:
    _PD_OK = False

try:
    import yfinance as yf
    _YF_OK = True
except ImportError:
    _YF_OK = False

# ── GDELT config ────────────────────────────────────────────────────────────

GDELT_BASE = "http://data.gdeltproject.org/gdeltv2"

# UTC hours to try per day (most-preferred first)
_HOUR_CANDIDATES = ["180000", "120000", "060000", "000000"]

# Key geopolitical actor country codes (GDELT CAMEO format)
_KEY_COUNTRIES = {"US", "CHN", "RUS", "IRN", "ISR", "PRK", "UKR", "TWN", "SAU"}

# Column positions in GDELT v2 export TSV (0-indexed, no header)
_USECOLS   = [7, 17, 29, 30, 31, 34]
_COL_NAMES = [
    "Actor1CountryCode", "Actor2CountryCode",
    "QuadClass", "GoldsteinScale", "NumMentions", "AvgTone",
]

MAX_EVENTS_PER_DAY = 100


# ── GDELT helpers ────────────────────────────────────────────────────────────

def _fetch_gdelt_day(date: datetime) -> "Optional[pd.DataFrame]":
    """
    Download one GDELT 15-min snapshot for the given date.
    Tries 18:00, 12:00, 06:00, 00:00 UTC in order.
    Returns a filtered DataFrame (QuadClass=4, key countries) or None.
    """
    if not _PD_OK:
        return None

    date_str = date.strftime("%Y%m%d")

    for hour in _HOUR_CANDIDATES:
        url = f"{GDELT_BASE}/{date_str}{hour}.export.CSV.zip"
        try:
            r = requests.get(url, timeout=25)
            if r.status_code != 200:
                continue

            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                fname = z.namelist()[0]
                with z.open(fname) as f:
                    try:
                        df = pd.read_csv(
                            f, sep="\t", header=None,
                            usecols=_USECOLS,
                            low_memory=False,
                            on_bad_lines="skip",
                        )
                    except TypeError:
                        # pandas < 1.3 fallback
                        df = pd.read_csv(
                            f, sep="\t", header=None,
                            usecols=_USECOLS,
                            low_memory=False,
                            error_bad_lines=False,
                        )

                    df.columns = _COL_NAMES
                    df["QuadClass"]      = pd.to_numeric(df["QuadClass"],      errors="coerce")
                    df["GoldsteinScale"] = pd.to_numeric(df["GoldsteinScale"], errors="coerce")
                    df["NumMentions"]    = pd.to_numeric(df["NumMentions"],    errors="coerce").fillna(1)
                    df["AvgTone"]        = pd.to_numeric(df["AvgTone"],        errors="coerce")

                    # Material conflict only (QuadClass = 4)
                    df = df[df["QuadClass"] == 4].copy()

                    # At least one actor must be a key geopolitical country
                    mask = (
                        df["Actor1CountryCode"].isin(_KEY_COUNTRIES) |
                        df["Actor2CountryCode"].isin(_KEY_COUNTRIES)
                    )
                    df = df[mask]

                    if df.empty:
                        continue

                    # Keep top-N most-covered events
                    if len(df) > MAX_EVENTS_PER_DAY:
                        df = df.nlargest(MAX_EVENTS_PER_DAY, "NumMentions")

                    return df

        except Exception:
            continue

    return None


def fetch_gdelt_7day() -> dict:
    """
    Fetch 7 daily GDELT snapshots (yesterday → 7 days ago).
    Aggregate into a single geopolitical stress reading.

    Returns:
      gdelt_ok        : bool
      days_fetched    : int (0–7)
      event_count     : int
      goldstein_avg   : float  (-10 worst … +10 best)
      tone_avg        : float  (negative = hostile media tone)
      conflict_score  : float  (0–100, higher = more conflict)
      tone_score      : float  (0–100, higher = more hostile)
      us_chn_ratio    : float  (%, fraction that are US↔CHN events)
    """
    # Try disk cache first (survives server restarts)
    cached = _load_disk_cache()
    if cached:
        return cached

    now_utc = datetime.now(timezone.utc)
    frames = []

    for days_ago in range(1, 8):          # yesterday to 7 days ago
        target = now_utc - timedelta(days=days_ago)
        df = _fetch_gdelt_day(target)
        if df is not None and not df.empty:
            frames.append(df)

    if not frames:
        empty = {"gdelt_ok": False, "days_fetched": 0, "event_count": 0}
        return empty

    combined     = pd.concat(frames, ignore_index=True)
    weights      = combined["NumMentions"].clip(lower=1)
    goldstein_avg = float((combined["GoldsteinScale"] * weights).sum() / weights.sum())
    tone_avg      = float((combined["AvgTone"]        * weights).sum() / weights.sum())
    event_count   = len(combined)

    # US↔CHN bilateral conflicts
    us_chn = combined[
        combined["Actor1CountryCode"].isin({"US", "CHN"}) &
        combined["Actor2CountryCode"].isin({"US", "CHN"})
    ]
    us_chn_ratio = len(us_chn) / max(event_count, 1) * 100

    # Normalize to 0–100:
    #   GoldsteinScale: -10 → 100 (extreme conflict), +10 → 0 (extreme cooperation)
    conflict_score = max(0.0, min(100.0, (-goldstein_avg + 10) / 20 * 100))
    #   AvgTone: −20 → 100 (very hostile), 0 → 50, +20 → 0
    tone_score     = max(0.0, min(100.0, (-tone_avg + 20) / 40 * 100))

    result = {
        "gdelt_ok":       True,
        "days_fetched":   len(frames),
        "event_count":    event_count,
        "goldstein_avg":  round(goldstein_avg, 2),
        "tone_avg":       round(tone_avg, 2),
        "conflict_score": round(conflict_score, 1),
        "tone_score":     round(tone_score, 1),
        "us_chn_ratio":   round(us_chn_ratio, 1),
    }
    _save_disk_cache(result)
    return result


# ── yfinance helpers ─────────────────────────────────────────────────────────

def _fetch_vix() -> Optional[float]:
    """Latest VIX closing value."""
    if not _YF_OK:
        return None
    try:
        hist = yf.Ticker("^VIX").history(period="5d")
        if not hist.empty:
            return round(float(hist["Close"].iloc[-1]), 2)
    except Exception:
        pass
    return None


def _fetch_usdcnh_trend() -> Optional[float]:
    """
    USD/CNH 30-day percentage change.
    Positive = USD strengthened vs CNH = US-China financial tension rising.
    Tries multiple tickers in case one is unavailable from yfinance.
    """
    if not _YF_OK:
        return None
    for ticker in ["USDCNH=X", "CNH=X", "USDCNY=X"]:
        try:
            hist = yf.Ticker(ticker).history(period="40d")
            if len(hist) >= 20:
                recent = float(hist["Close"].iloc[-1])
                past   = float(hist["Close"].iloc[-22])
                return round((recent - past) / past * 100, 2)
        except Exception:
            continue
    return None


# ── Main entry point ─────────────────────────────────────────────────────────

def fetch_layer1_raw() -> dict:
    """
    Full Layer 1 raw data fetch.
    GDELT 7-day rolling + VIX + USD/CNH trend.
    """
    return {
        "gdelt":        fetch_gdelt_7day(),
        "vix":          _fetch_vix(),
        "usdcnh_trend": _fetch_usdcnh_trend(),
        "fetched_at":   datetime.now().isoformat(),
    }
