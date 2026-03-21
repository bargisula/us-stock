import os
import datetime
import requests
import calendar as _cal
from concurrent.futures import ThreadPoolExecutor, as_completed
from fastapi import APIRouter
from utils.cache import market_cache

router = APIRouter()

FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY")
FRED_API_KEY = os.getenv("FRED_API_KEY")
FMP_API_KEY = os.getenv("FMP_API_KEY")

# ---------------------------------------------------------------------------
# FOMC decision dates — Fed publishes the full-year schedule each January.
# Only these need hardcoding; all other releases come from FRED API.
# ---------------------------------------------------------------------------
_FOMC_DATES = {
    2025: ["2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18",
           "2025-07-30", "2025-09-17", "2025-10-29", "2025-12-10"],
    2026: ["2026-01-28", "2026-03-18", "2026-04-29", "2026-06-10",
           "2026-07-29", "2026-09-16", "2026-10-28", "2026-12-09"],
    2027: ["2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09",
           "2027-07-28", "2027-09-15", "2027-10-27", "2027-12-08"],
}

# FRED release_id → (English name, Chinese name, release time UTC, series_id)
_FRED_RELEASES = {
    10:  ("CPI",                "消費者物價指數",  "13:30", "CPIAUCSL"),
    46:  ("PPI",                "生產者物價指數",  "13:30", "PPIACO"),
    50:  ("Nonfarm Payrolls",   "非農就業人數",    "13:30", "PAYEMS"),
    53:  ("GDP",                "GDP初估值",       "13:30", "GDP"),
    54:  ("Core PCE",           "核心PCE物價",     "13:30", "PCEPILFE"),
    9:   ("Retail Sales",       "零售銷售",        "13:30", "RSXFS"),
    27:  ("Housing Starts",     "新屋開工",        "13:30", "HOUST"),
    95:  ("Durable Goods",      "耐久財訂單",      "13:30", "DGORDER"),
    291: ("Existing Home Sales","成屋銷售",        "15:00", "EXHOSLUSM495S"),
    91:  ("Consumer Sentiment", "消費者信心指數",  "15:00", "UMCSENT"),
}


def _fetch_fred_release_dates(release_id: int, from_date: str, to_date: str, api_key: str) -> list:
    """
    Query FRED /release/dates for scheduled release dates in [from_date, to_date].
    Returns a list of date strings "YYYY-MM-DD".
    """
    url = (
        f"https://api.stlouisfed.org/fred/release/dates"
        f"?release_id={release_id}"
        f"&realtime_start={from_date}&realtime_end={to_date}"
        f"&include_release_dates_with_no_data=true"
        f"&sort_order=asc&file_type=json&api_key={api_key}"
    )
    try:
        res = requests.get(url, timeout=10).json()
        return [d["date"] for d in res.get("release_dates", [])
                if d.get("date", "").startswith(from_date[:7])]
    except Exception:
        return []


def _fetch_fred_obs(series_id, api_key):
    """
    Fetch observations for a series from FRED.
    If it's an index (value > 20), fetch 14 months of data to calculate YoY%.
    Returns (latest_value, prev_value).
    """
    limit = 20
    url = (
        f"https://api.stlouisfed.org/fred/series/observations"
        f"?series_id={series_id}&api_key={api_key}"
        f"&sort_order=desc&limit={limit}&file_type=json"
    )
    try:
        res = requests.get(url, timeout=10).json()
        obs = res.get("observations", [])
        if not obs:
            return None, None

        latest_raw = float(obs[0]["value"]) if obs[0]["value"] != "." else 0

        if latest_raw > 20:
            if len(obs) >= 13:
                v_now = latest_raw
                v_12m_ago = float(obs[12]["value"]) if obs[12]["value"] != "." else v_now
                latest = ((v_now / v_12m_ago) - 1) * 100

                v_prev = float(obs[1]["value"]) if obs[1]["value"] != "." else v_now
                v_13m_ago = float(obs[13]["value"]) if len(obs) > 13 and obs[13]["value"] != "." else v_prev
                prev = ((v_prev / v_13m_ago) - 1) * 100
                return latest, prev

        latest = obs[0]["value"] if len(obs) > 0 else None
        prev = obs[1]["value"] if len(obs) > 1 else None
        return latest, prev
    except Exception:
        return None, None


def _fetch_finnhub_econ(from_date: str, to_date: str, api_key: str) -> list:
    """Fetch US high-impact economic events from Finnhub (one HTTP request)."""
    try:
        url = (f"https://finnhub.io/api/v1/calendar/economic"
               f"?from={from_date}&to={to_date}&token={api_key}")
        res = requests.get(url, timeout=10).json()
        return res.get('economicCalendar', []) if isinstance(res, dict) else []
    except Exception:
        return []


def _fetch_fmp_econ(from_date: str, to_date: str, api_key: str) -> list:
    """Fetch US high-impact economic events from FMP (one HTTP request)."""
    try:
        url = (f"https://financialmodelingprep.com/api/v3/economic_calendar"
               f"?from={from_date}&to={to_date}&apikey={api_key}")
        res = requests.get(url, timeout=10).json()
        return res if isinstance(res, list) else []
    except Exception:
        return []


def _fetch_fred_indicator(rid, name, zh, time_utc, sid,
                          from_date, to_date, fred_api_key) -> dict:
    """Fetch both obs + release dates for ONE FRED indicator (2 HTTP requests)."""
    latest, prev = _fetch_fred_obs(sid, fred_api_key)
    dates = _fetch_fred_release_dates(rid, from_date, to_date, fred_api_key)
    return {"name": name, "zh": zh, "time_utc": time_utc,
            "latest": latest, "prev": prev, "dates": dates}


def generate_macro_schedule(year: int, month: int, fred_api_key: str = None) -> list:
    """
    Fetch major US economic release dates for the given month.

    Primary:  FRED API /release/dates (free, already integrated, returns real scheduled dates)
    Fallback: pattern-based estimation (used only when FRED key is missing or call fails)
    Always:   FOMC dates hardcoded (not in FRED release system)
    """
    events = []
    from_date = f"{year}-{month:02d}-01"
    to_date = f"{year}-{month:02d}-{_cal.monthrange(year, month)[1]}"

    def ev(name, zh, date_str: str, time_utc="13:30", source="FRED", prev_val="", actual_val=""):
        events.append({"event_name": name, "event_name_zh": zh,
                        "event_date": date_str, "event_time": time_utc,
                        "importance": "high", "previous": prev_val, "forecast": "",
                        "actual": actual_val, "source": source})

    # Primary: FRED release dates — all 10 indicators fetched concurrently
    if fred_api_key:
        def fmt(v):
            try:
                return f"{float(v):.2f}" if v is not None and v != "." else ""
            except Exception:
                return str(v) if v and v != "." else ""

        today_str = datetime.date.today().isoformat()
        with ThreadPoolExecutor(max_workers=10) as pool:
            fred_futures = [
                pool.submit(_fetch_fred_indicator,
                            rid, name, zh, time_utc, sid,
                            from_date, to_date, fred_api_key)
                for rid, (name, zh, time_utc, sid) in _FRED_RELEASES.items()
            ]
            for future in as_completed(fred_futures):
                r = future.result()
                a_str = fmt(r["latest"])
                p_str = fmt(r["prev"])
                for date_str in r["dates"]:
                    is_past = date_str < today_str
                    ev(r["name"], r["zh"], date_str, r["time_utc"], source="FRED",
                       prev_val=p_str, actual_val=a_str if is_past else "")

    # Fallback: pattern-based (only when FRED key absent)
    else:
        def _nth(wd, n):
            first = datetime.date(year, month, 1)
            delta = (wd - first.weekday()) % 7
            return (first + datetime.timedelta(days=delta + (n - 1) * 7)).isoformat()

        def _last(wd):
            last = datetime.date(year, month, _cal.monthrange(year, month)[1])
            return (last - datetime.timedelta(days=(last.weekday() - wd) % 7)).isoformat()

        ev("Nonfarm Payrolls",     "非農就業人數",     _nth(4, 1))
        ev("CPI",                  "消費者物價指數",   _nth(2, 2))
        ev("PPI",                  "生產者物價指數",
           (datetime.date.fromisoformat(_nth(2, 2)) + datetime.timedelta(1)).isoformat())
        ev("Retail Sales",         "零售銷售",         _nth(4, 2))
        ev("Housing Starts",       "新屋開工",         _nth(2, 3))
        ev("Consumer Confidence",  "消費者信心指數",   _last(1))
        ev("Core PCE",             "核心PCE物價",      _last(4))
        ev("Durable Goods Orders", "耐久財訂單",       _nth(3, 3))
        if month in (1, 4, 7, 10):
            ev("GDP Advance",      "GDP初估值",        _nth(3, 4))

    # FOMC: always hardcoded
    month_key = f"{year}-{month:02d}"
    for fomc_date in _FOMC_DATES.get(year, []):
        if fomc_date.startswith(month_key):
            ev("FOMC Rate Decision", "聯準會利率決議", fomc_date, "19:00", source="FOMC")

    return events


# ---------------------------------------------------------------------------
# GET /calendar/events
# ---------------------------------------------------------------------------

@router.get("/calendar/events")
async def get_calendar_events(year: int = None, month: int = None):
    from database import SessionLocal, EconomicEvent, EarningsEvent, Watchlist
    now = datetime.datetime.now()
    year = year or now.year
    month = month or now.month

    cache_key = f"calendar_{year}_{month}"
    cached = market_cache.get(cache_key)
    if cached:
        return cached

    db = SessionLocal()
    month_str_key = f"{year}-{month:02d}"
    last_fetch = db.query(EconomicEvent).filter(
        EconomicEvent.source == '__sentinel__',
        EconomicEvent.event_name_zh == month_str_key
    ).order_by(EconomicEvent.fetched_at.desc()).first()
    cache_fresh = last_fetch and last_fetch.fetched_at > datetime.datetime.utcnow() - datetime.timedelta(hours=24)
    cached_econ = db.query(EconomicEvent).filter(
        EconomicEvent.source != '__sentinel__',
        EconomicEvent.event_date.like(f"{month_str_key}%")
    ).all() if cache_fresh else []

    if not cache_fresh:
        from_date = f"{year}-{month:02d}-01"
        to_date = f"{year}-{month:02d}-31"

        translation = {
            "CPI": "消費者物價指數", "Core CPI": "核心消費者物價",
            "PPI": "生產者物價指數", "Core PPI": "核心生產者物價",
            "PCE": "個人消費支出物價", "Core PCE": "核心PCE物價",
            "Non Farm Payrolls": "非農就業人數", "Nonfarm Payrolls": "非農就業人數",
            "Unemployment Rate": "失業率",
            "Initial Jobless Claims": "初領失業金", "Jobless Claims": "初領失業金",
            "FOMC": "聯準會利率決議", "Fed Interest Rate": "聯準會利率決議",
            "GDP": "國內生產毛額",
            "Retail Sales": "零售銷售",
            "ISM Manufacturing": "ISM製造業PMI", "ISM Services": "ISM服務業PMI",
            "Consumer Confidence": "消費者信心指數",
            "Durable Goods": "耐久財訂單",
            "Housing Starts": "新屋開工", "Existing Home Sales": "成屋銷售",
            "Trade Balance": "貿易差額",
        }

        db.query(EconomicEvent).filter(
            EconomicEvent.event_date.like(f"{month_str_key}%")
        ).delete(synchronize_session=False)
        db.query(EconomicEvent).filter(
            EconomicEvent.source == '__sentinel__',
            EconomicEvent.event_name_zh == month_str_key
        ).delete(synchronize_session=False)
        db.add(EconomicEvent(event_name='__sentinel__', event_name_zh=month_str_key,
                             event_date='', event_time='', importance='',
                             previous='', forecast='', actual='', source='__sentinel__'))

        today_str = datetime.date.today().isoformat()

        # ── 並發抓取 Finnhub + FMP（同時送出，節省一個 RTT）────────────────
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_finnhub = (pool.submit(_fetch_finnhub_econ, from_date, to_date, FINNHUB_API_KEY)
                         if FINNHUB_API_KEY else None)
            f_fmp = (pool.submit(_fetch_fmp_econ, from_date, to_date, FMP_API_KEY)
                     if FMP_API_KEY else None)
            finnhub_events = f_finnhub.result() if f_finnhub else []
            fmp_events     = f_fmp.result()     if f_fmp     else []

        # Process Finnhub results
        for e in finnhub_events:
            if e.get('country', '') != 'US':
                continue
            impact = str(e.get('impact', '')).lower()
            if impact not in ('high', '3'):
                continue
            name = e.get('event', '')
            name_zh = next((v for k, v in translation.items() if k in name), name)
            raw_time = e.get('time', '')
            event_date = raw_time.split(' ')[0] if ' ' in raw_time else raw_time[:10]
            event_time = raw_time.split(' ')[1][:5] if ' ' in raw_time else ''
            is_past = event_date < today_str
            db.add(EconomicEvent(
                event_name=name, event_name_zh=name_zh,
                event_date=event_date, event_time=event_time,
                importance="high",
                previous=str(e.get('prev', '')),
                forecast=str(e.get('estimate', '')),
                actual=str(e.get('actual', '')) if is_past else '',
                source="Finnhub"
            ))

        # Process FMP results
        for e in fmp_events:
            if e.get('importance', '').lower() != 'high':
                continue
            name = e.get('event', '')
            name_zh = next((v for k, v in translation.items() if k in name), name)
            ev_date = e.get('date', '').split(' ')[0]
            is_past = ev_date < today_str
            db.add(EconomicEvent(
                event_name=name, event_name_zh=name_zh,
                event_date=ev_date,
                event_time=e.get('date', '').split(' ')[1] if ' ' in e.get('date', '') else "",
                importance="high",
                previous=str(e.get('previous', '')),
                forecast=str(e.get('estimate', '')),
                actual=str(e.get('actual', '')) if is_past else '',
                source="FMP"
            ))

        # Final fallback: FRED-based schedule
        fetched_count = db.query(EconomicEvent).filter(EconomicEvent.source != '__sentinel__').count()
        if fetched_count == 0:
            for e in generate_macro_schedule(year, month, fred_api_key=FRED_API_KEY):
                db.add(EconomicEvent(**{k: e[k] for k in
                    ('event_name', 'event_name_zh', 'event_date', 'event_time',
                     'importance', 'previous', 'forecast', 'actual', 'source')}))

        db.commit()
        cached_econ = db.query(EconomicEvent).filter(
            EconomicEvent.source != '__sentinel__',
            EconomicEvent.event_date.like(f"{month_str_key}%")
        ).all()

    # Earnings from Watchlist with DB Cache
    watchlist_stocks = db.query(Watchlist).all()
    month_str = f"{year}-{month:02d}"

    cached_earnings = db.query(EarningsEvent).filter(
        EarningsEvent.report_date.like(f"{month_str}%"),
        EarningsEvent.fetched_at > datetime.datetime.utcnow() - datetime.timedelta(hours=24)
    ).all()

    earnings = []
    if cached_earnings:
        for e in cached_earnings:
            earnings.append({
                "type": "earnings", "symbol": e.symbol, "name": e.name,
                "date": e.report_date, "time": e.report_time, "eps_estimate": e.eps_estimate
            })
    elif watchlist_stocks and FINNHUB_API_KEY:
        from_str = f"{year}-{month:02d}-01"
        to_str = (datetime.datetime(year, month, 1) + datetime.timedelta(days=31)).strftime("%Y-%m-%d")

        db.query(EarningsEvent).filter(EarningsEvent.report_date.like(f"{month_str}%")).delete()

        def fetch_earnings(w):
            try:
                url = f"https://finnhub.io/api/v1/calendar/earnings?from={from_str}&to={to_str}&symbol={w.symbol}&token={FINNHUB_API_KEY}"
                res = requests.get(url, timeout=10).json()
                items = []
                if 'earningsCalendar' in res:
                    for e in res['earningsCalendar']:
                        items.append((w.name, e))
                return items
            except:
                return []

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = {pool.submit(fetch_earnings, w): w for w in watchlist_stocks}
            for fut in as_completed(futures):
                for name, e in fut.result():
                    db.add(EarningsEvent(
                        symbol=e['symbol'], name=name, report_date=e['date'],
                        report_time=e.get('hour', '--'), eps_estimate=e.get('epsEstimate')
                    ))
                    earnings.append({
                        "type": "earnings", "symbol": e['symbol'], "name": name,
                        "date": e['date'], "time": e.get('hour', '--'), "eps_estimate": e.get('epsEstimate')
                    })
        db.commit()

    econ = [{"type": "economic", "name": e.event_name_zh, "date": e.event_date, "time": e.event_time, "prev": e.previous, "forecast": e.forecast, "actual": e.actual} for e in cached_econ]

    db.close()
    result = sorted(econ + earnings, key=lambda x: x['date'])
    market_cache.set(cache_key, result, ttl=3600)
    return result


# ---------------------------------------------------------------------------
# GET /debug/finnhub-calendar
# ---------------------------------------------------------------------------

@router.get("/debug/finnhub-calendar")
async def debug_finnhub_calendar():
    """Debug endpoint: shows raw Finnhub economic calendar response for current month"""
    if not FINNHUB_API_KEY:
        return {"error": "FINNHUB_API_KEY not set"}
    now = datetime.datetime.now()
    from_date = f"{now.year}-{now.month:02d}-01"
    to_date = f"{now.year}-{now.month:02d}-31"
    url = f"https://finnhub.io/api/v1/calendar/economic?from={from_date}&to={to_date}&token={FINNHUB_API_KEY}"
    try:
        res = requests.get(url, timeout=10).json()
        events = res.get('economicCalendar', []) if isinstance(res, dict) else res
        us_events = [e for e in events if isinstance(e, dict) and e.get('country') == 'US'] if isinstance(events, list) else []
        impact_values = list(set(str(e.get('impact', '')) for e in us_events))
        return {
            "url": url.replace(FINNHUB_API_KEY, "***"),
            "raw_type": type(res).__name__,
            "top_level_keys": list(res.keys()) if isinstance(res, dict) else None,
            "total_events": len(events) if isinstance(events, list) else 0,
            "us_events_count": len(us_events),
            "impact_values_found": impact_values,
            "sample_us_events": us_events[:3]
        }
    except Exception as e:
        return {"error": str(e)}
