import os
import datetime
import json
import yaml
import time
import io
import base64
import urllib.parse
import re
import asyncio
from typing import List, Optional
from fastapi import FastAPI, HTTPException, Request, UploadFile, File
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import yfinance as yf
import requests
import pandas as pd
import feedparser
from PIL import Image
try:
    import pytesseract
except ImportError:
    pytesseract = None

from dotenv import load_dotenv
from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime, Float
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
import numpy as np

load_dotenv()

# --- Cache Setup ---
class SimpleCache:
    def __init__(self, default_ttl=300):
        self.cache = {}
        self.default_ttl = default_ttl

    def get(self, key):
        if key in self.cache:
            data, expiry = self.cache[key]
            if time.time() < expiry:
                return data
            else:
                del self.cache[key]
        return None

    def set(self, key, data, ttl=None):
        ttl = ttl or self.default_ttl
        self.cache[key] = (data, time.time() + ttl)

market_cache = SimpleCache(default_ttl=300) 
stock_cache = SimpleCache(default_ttl=120)  

# --- Database Setup ---
DATABASE_URL = "sqlite:///./notes.db"
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

class Note(Base):
    __tablename__ = "notes"
    id = Column(Integer, primary_key=True, index=True)
    ticker = Column(String, index=True)
    title = Column(String, nullable=True)
    price = Column(Float, nullable=True)
    rsi = Column(Float, nullable=True)
    action_type = Column(String, index=True)
    content = Column(Text)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

class Watchlist(Base):
    __tablename__ = "watchlist"
    id = Column(Integer, primary_key=True, index=True)
    symbol = Column(String, unique=True, index=True)
    name = Column(String)
    group_tag = Column(String, default="觀察中") # 觀察中 / 準備買 / 已持有
    target_price = Column(Float, nullable=True)
    stop_loss = Column(Float, nullable=True)
    note = Column(Text, nullable=True)
    added_at = Column(DateTime, default=datetime.datetime.utcnow)

class MacroCache(Base):
    __tablename__ = "macro_cache"
    id = Column(Integer, primary_key=True, index=True)
    indicator_key = Column(String, index=True)
    value = Column(Float)
    prev_value = Column(Float)
    unit = Column(String)
    fetched_at = Column(DateTime, default=datetime.datetime.utcnow)
    release_date = Column(String, nullable=True)

class MacroScenarioCache(Base):
    __tablename__ = "macro_scenario_cache"
    id = Column(Integer, primary_key=True, index=True)
    generated_date = Column(String, index=True) # YYYY-MM-DD
    regime_quadrant = Column(String)
    regime_description = Column(String)
    recession_probability = Column(Float)
    scenario_base_json = Column(Text)
    scenario_bull_json = Column(Text)
    scenario_bear_json = Column(Text)
    generated_at = Column(DateTime, default=datetime.datetime.utcnow)
    gdp_value = Column(Float, nullable=True)
    cpi_value = Column(Float, nullable=True)
    macro_ai_summary = Column(Text, nullable=True)

class EconomicEvent(Base):
    __tablename__ = "economic_events"
    id = Column(Integer, primary_key=True, index=True)
    event_name = Column(String)
    event_name_zh = Column(String)
    event_date = Column(String, index=True)
    event_time = Column(String)
    importance = Column(String)
    previous = Column(String, nullable=True)
    forecast = Column(String, nullable=True)
    actual = Column(String, nullable=True)
    source = Column(String)
    fetched_at = Column(DateTime, default=datetime.datetime.utcnow)

class EarningsEvent(Base):
    __tablename__ = "earnings_events"
    id = Column(Integer, primary_key=True, index=True)
    symbol = Column(String, index=True)
    name = Column(String)
    report_date = Column(String, index=True)
    report_time = Column(String)
    eps_estimate = Column(Float, nullable=True)
    fetched_at = Column(DateTime, default=datetime.datetime.utcnow)

class CompanySummary(Base):
    __tablename__ = "company_summaries"
    id = Column(Integer, primary_key=True, index=True)
    ticker = Column(String, index=True)
    company_name = Column(String)
    fiscal_year = Column(Integer)
    business_scope = Column(Text)
    main_markets = Column(Text)
    upstream = Column(Text)
    downstream = Column(Text)
    moat = Column(Text)
    risks = Column(Text)
    financial_performance = Column(Text)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow)

class ResearchArticle(Base):
    __tablename__ = "research_articles"
    id = Column(Integer, primary_key=True, index=True)
    keyword = Column(String, unique=True, index=True)
    title = Column(String)
    tags = Column(String) # JSON string
    tickers = Column(String) # JSON string
    section_recent = Column(Text)
    section_background = Column(Text)
    section_players = Column(Text)
    section_risks = Column(Text)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, onupdate=datetime.datetime.utcnow)

class ArticleSource(Base):
    __tablename__ = "article_sources"
    id = Column(Integer, primary_key=True, index=True)
    article_id = Column(Integer, index=True)
    headline = Column(String)
    url = Column(String)
    source_name = Column(String)
    published_at = Column(String)

class DailyMarketCommentary(Base):
    __tablename__ = "daily_market_commentary"
    id = Column(Integer, primary_key=True, index=True)
    trade_date = Column(String, index=True) # YYYY-MM-DD
    commentary_equity = Column(Text)
    commentary_hedge = Column(Text)
    commentary_commodity = Column(Text)
    commentary_rates = Column(Text)
    generated_at = Column(DateTime, default=datetime.datetime.utcnow)

class NewsCache(Base):
    __tablename__ = "news_cache"
    id = Column(Integer, primary_key=True, index=True)
    fetched_at = Column(DateTime, default=datetime.datetime.utcnow)
    source = Column(String)
    category = Column(String)
    title_original = Column(String)
    title_zh = Column(String)
    link = Column(String)
    published = Column(String)
    published_ts = Column(Float)

def migrate_db():
    import sqlite3
    try:
        conn = sqlite3.connect("notes.db")
        cursor = conn.cursor()
        # Ensure new tables/columns exist
        try: cursor.execute("ALTER TABLE research_articles ADD COLUMN updated_at DATETIME")
        except: pass
        try: cursor.execute("ALTER TABLE notes ADD COLUMN title TEXT")
        except: pass
        try: cursor.execute("ALTER TABLE macro_scenario_cache ADD COLUMN gdp_value REAL")
        except: pass
        try: cursor.execute("ALTER TABLE macro_scenario_cache ADD COLUMN cpi_value REAL")
        except: pass
        try: cursor.execute("ALTER TABLE macro_scenario_cache ADD COLUMN macro_ai_summary TEXT")
        except: pass
        
        # New Tables for Modules
        new_tables = ['watchlist', 'macro_cache', 'macro_scenario_cache', 'economic_events', 'earnings_events']
        for table in new_tables:
            cursor.execute(f"SELECT name FROM sqlite_master WHERE type='table' AND name='{table}'")
            if not cursor.fetchone():
                Base.metadata.tables[table].create(engine)
        
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='daily_market_commentary'")
        if not cursor.fetchone():
            Base.metadata.tables['daily_market_commentary'].create(engine)
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='news_cache'")
        if not cursor.fetchone():
            Base.metadata.tables['news_cache'].create(engine)
        
        # Force refresh macro cache to fix 327% issue
        try: cursor.execute("DELETE FROM macro_cache")
        except: pass
        
        # Clear stale sentinel so calendar re-fetches with new Finnhub source on next load
        try: cursor.execute("DELETE FROM economic_events WHERE source = '__sentinel__' OR event_name = '__sentinel__'")
        except: pass
        conn.commit()
        conn.close()
    except: pass

migrate_db()
Base.metadata.create_all(bind=engine)

# --- FastAPI Setup ---
app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
FRED_API_KEY = os.getenv("FRED_API_KEY")
FMP_API_KEY = os.getenv("FMP_API_KEY")

import calendar as _cal

# FOMC decision dates — Fed publishes the full-year schedule each January.
# Only these need hardcoding; all other releases come from FRED API.
_FOMC_DATES = {
    2025: ["2025-01-29","2025-03-19","2025-05-07","2025-06-18",
           "2025-07-30","2025-09-17","2025-10-29","2025-12-10"],
    2026: ["2026-01-28","2026-03-18","2026-04-29","2026-06-10",
           "2026-07-29","2026-09-16","2026-10-28","2026-12-09"],
    2027: ["2027-01-27","2027-03-17","2027-04-28","2027-06-09",
           "2027-07-28","2027-09-15","2027-10-27","2027-12-08"],
}

# FRED release_id → (English name, Chinese name, release time UTC, series_id)
_FRED_RELEASES = {
    # All IDs verified via https://fred.stlouisfed.org/releases
    # Weekly releases (Initial Claims rid=180, H.15 rid=22) intentionally excluded
    10:  ("CPI",               "消費者物價指數",  "13:30", "CPIAUCSL"),
    46:  ("PPI",               "生產者物價指數",  "13:30", "PPIACO"),
    50:  ("Nonfarm Payrolls",  "非農就業人數",    "13:30", "PAYEMS"),
    53:  ("GDP",               "GDP初估值",       "13:30", "GDP"),
    54:  ("Core PCE",          "核心PCE物價",     "13:30", "PCEPILFE"),
    9:   ("Retail Sales",      "零售銷售",        "13:30", "RSXFS"),
    27:  ("Housing Starts",    "新屋開工",        "13:30", "HOUST"),
    95:  ("Durable Goods",     "耐久財訂單",      "13:30", "DGORDER"),
    291: ("Existing Home Sales","成屋銷售",       "15:00", "EXHOSLUSM495S"),
    91:  ("Consumer Sentiment","消費者信心指數",  "15:00", "UMCSENT"),
}

def _fetch_fred_release_dates(release_id: int, from_date: str, to_date: str, api_key: str) -> list[str]:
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
    # Fetch more data if we suspect it's an index series needing YoY% calculation
    limit = 20
    url = (
        f"https://api.stlouisfed.org/fred/series/observations"
        f"?series_id={series_id}&api_key={api_key}"
        f"&sort_order=desc&limit={limit}&file_type=json"
    )
    try:
        res = requests.get(url, timeout=10).json()
        obs = res.get("observations", [])
        if not obs: return None, None
        
        latest_raw = float(obs[0]["value"]) if obs[0]["value"] != "." else 0
        
        # If value > 20, calculate YoY%
        if latest_raw > 20:
            if len(obs) >= 13:
                v_now = latest_raw
                v_12m_ago = float(obs[12]["value"]) if obs[12]["value"] != "." else v_now
                latest = ((v_now / v_12m_ago) - 1) * 100
                
                v_prev = float(obs[1]["value"]) if obs[1]["value"] != "." else v_now
                v_13m_ago = float(obs[13]["value"]) if len(obs) > 13 and obs[13]["value"] != "." else v_prev
                prev = ((v_prev / v_13m_ago) - 1) * 100
                return latest, prev
        
        # Default: just return the two most recent
        latest = obs[0]["value"] if len(obs) > 0 else None
        prev = obs[1]["value"] if len(obs) > 1 else None
        return latest, prev
    except Exception:
        return None, None

@app.get("/stock/factor-radar/{symbol}")
async def get_factor_radar(symbol: str):
    symbol = symbol.upper()
    cached = stock_cache.get(f"radar_{symbol}")
    if cached: return cached
    
    try:
        ticker = yf.Ticker(symbol)
        info = ticker.info
        hist = ticker.history(period="1y")
        if hist.empty: raise ValueError("No history")
        
        # --- 1. Value Score ---
        pe = info.get('trailingPE')
        pb = info.get('priceToBook')
        ev_ebitda = info.get('enterpriseToEbitda')
        
        def score_pe(v):
            if v is None: return 5
            if v < 10: return 9
            if v < 15: return 7
            if v < 20: return 5
            if v < 30: return 3
            return 1
        def score_pb(v):
            if v is None: return 5
            if v < 1: return 9
            if v < 2: return 7
            if v < 3: return 5
            if v < 5: return 3
            return 1
        def score_ev(v):
            if v is None: return 5
            if v < 8: return 9
            if v < 12: return 7
            if v < 18: return 5
            if v < 25: return 3
            return 1
        
        val_score = np.mean([score_pe(pe), score_pb(pb), score_ev(ev_ebitda)])
        
        # --- 2. Growth Score ---
        eg = info.get('earningsGrowth')
        rg = info.get('revenueGrowth')
        
        def score_growth(v):
            if v is None: return 5
            if v > 0.3: return 9
            if v > 0.15: return 7
            if v > 0.05: return 5
            if v > 0: return 3
            return 1
        
        growth_score = np.mean([score_growth(eg), score_growth(rg)])
        
        # --- 3. Momentum Score ---
        close = hist['Close']
        ret_6m = (close.iloc[-1] / close.iloc[-126]) - 1 if len(close) >= 126 else 0
        ret_12m = (close.iloc[-1] / close.iloc[0]) - 1 if len(close) >= 252 else ret_6m
        
        def score_mom(v):
            if v > 0.4: return 9
            if v > 0.2: return 7
            if v > 0: return 5
            if v > -0.2: return 3
            return 1
        
        mom_score = np.mean([score_mom(ret_6m), score_mom(ret_12m)])
        
        # --- 4. Quality Score ---
        roe = info.get('returnOnEquity')
        opm = info.get('operatingMargins')
        fcf = info.get('freeCashflow', 0)
        mcap = info.get('marketCap', 1)
        fcf_yield = fcf / mcap if mcap else 0
        
        def score_roe(v):
            if v is None: return 5
            if v > 0.3: return 9
            if v > 0.2: return 7
            if v > 0.1: return 5
            if v > 0: return 3
            return 1
        def score_opm(v):
            if v is None: return 5
            if v > 0.25: return 9
            if v > 0.15: return 7
            if v > 0.08: return 5
            if v > 0: return 3
            return 1
        def score_fcf(v):
            if v > 0.08: return 9
            if v > 0.04: return 7
            if v > 0.02: return 5
            if v > 0: return 3
            return 1
            
        qual_score = np.mean([score_roe(roe), score_opm(opm), score_fcf(fcf_yield)])
        
        # --- 5. Risk Score ---
        beta = info.get('beta')
        de = info.get('debtToEquity')
        vol = hist['Close'].pct_change().std() * np.sqrt(252) * 100
        
        def score_beta(v):
            if v is None: return 5
            if v < 0.5: return 9
            if v < 0.8: return 7
            if v < 1.2: return 5
            if v < 1.5: return 3
            return 1
        def score_de(v):
            if v is None: return 5
            if v < 30: return 9
            if v < 60: return 7
            if v < 100: return 5
            if v < 150: return 3
            return 1
        def score_vol(v):
            if v < 15: return 9
            if v < 25: return 7
            if v < 35: return 5
            if v < 50: return 3
            return 1
            
        risk_score = np.mean([score_beta(beta), score_de(de), score_vol(vol)])
        
        res = {
            "symbol": symbol,
            "scores": {
                "value": round(float(val_score), 1),
                "growth": round(float(growth_score), 1),
                "momentum": round(float(mom_score), 1),
                "quality": round(float(qual_score), 1),
                "risk": round(float(risk_score), 1)
            },
            "details": {
                "pe": pe, "pb": pb, "ev_ebitda": ev_ebitda,
                "eps_growth": eg, "rev_growth": rg,
                "return_6m": round(float(ret_6m), 3), "return_12m": round(float(ret_12m), 3),
                "roe": roe, "op_margin": opm, "fcf_yield": round(float(fcf_yield), 3),
                "beta": beta, "de_ratio": de, "volatility": round(float(vol), 1)
            }
        }
        stock_cache.set(f"radar_{symbol}", res, ttl=120)
        return res
    except Exception as e:
        return {"error": str(e)}

def generate_macro_schedule(year: int, month: int, fred_api_key: str = None) -> list:
    """
    Fetch major US economic release dates for the given month.

    Primary:  FRED API /release/dates (free, already integrated, returns real scheduled dates)
    Fallback: pattern-based estimation (used only when FRED key is missing or call fails)
    Always:   FOMC dates hardcoded (not in FRED release system)
    """
    events = []
    from_date = f"{year}-{month:02d}-01"
    to_date   = f"{year}-{month:02d}-{_cal.monthrange(year, month)[1]}"

    def ev(name, zh, date_str: str, time_utc="13:30", source="FRED", prev_val="", actual_val=""):
        events.append({"event_name": name, "event_name_zh": zh,
                        "event_date": date_str, "event_time": time_utc,
                        "importance": "high", "previous": prev_val, "forecast": "",
                        "actual": actual_val, "source": source})

    # ── Primary: FRED release dates ──────────────────────────────────────────
    if fred_api_key:
        for rid, (name, zh, time_utc, sid) in _FRED_RELEASES.items():
            latest, prev = _fetch_fred_obs(sid, fred_api_key)
            
            def fmt(v):
                try:
                    return f"{float(v):.2f}" if v is not None and v != "." else ""
                except:
                    return str(v) if v and v != "." else ""
            
            a_str = fmt(latest)
            p_str = fmt(prev)

            today_str = datetime.date.today().isoformat()
            for date_str in _fetch_fred_release_dates(rid, from_date, to_date, fred_api_key):
                is_past = date_str < today_str
                ev(name, zh, date_str, time_utc, source="FRED",
                   prev_val=p_str, actual_val=a_str if is_past else "")

    # ── Fallback: pattern-based (only when FRED key absent) ──────────────────
    else:
        def _nth(wd, n):
            first = datetime.date(year, month, 1)
            delta = (wd - first.weekday()) % 7
            return (first + datetime.timedelta(days=delta + (n-1)*7)).isoformat()
        def _last(wd):
            last = datetime.date(year, month, _cal.monthrange(year, month)[1])
            return (last - datetime.timedelta(days=(last.weekday()-wd)%7)).isoformat()

        ev("Nonfarm Payrolls",     "非農就業人數",     _nth(4,1))  # 1st Friday
        ev("CPI",                  "消費者物價指數",   _nth(2,2))  # 2nd Wednesday
        ev("PPI",                  "生產者物價指數",
           (datetime.date.fromisoformat(_nth(2,2))+datetime.timedelta(1)).isoformat())
        ev("Retail Sales",         "零售銷售",         _nth(4,2))  # 2nd Friday
        ev("Housing Starts",       "新屋開工",         _nth(2,3))  # 3rd Wednesday
        ev("Consumer Confidence",  "消費者信心指數",   _last(1))   # last Tuesday
        ev("Core PCE",             "核心PCE物價",      _last(4))   # last Friday
        ev("Durable Goods Orders", "耐久財訂單",       _nth(3,3))
        if month in (1, 4, 7, 10):
            ev("GDP Advance",      "GDP初估值",        _nth(3,4))  # 4th Thursday

    # ── FOMC: always hardcoded ────────────────────────────────────────────────
    month_key = f"{year}-{month:02d}"
    for fomc_date in _FOMC_DATES.get(year, []):
        if fomc_date.startswith(month_key):
            ev("FOMC Rate Decision", "聯準會利率決議", fomc_date, "19:00", source="FOMC")

    return events

class NoteCreate(BaseModel):
    ticker: str
    title: Optional[str] = None
    content: str
    price: Optional[float] = None
    rsi: Optional[float] = None
    action_type: str = "WATCH"

class WatchlistCreate(BaseModel):
    symbol: str
    group_tag: str = "觀察中"
    target_price: Optional[float] = None
    stop_loss: Optional[float] = None
    note: Optional[str] = None

class WatchlistPatch(BaseModel):
    group_tag: Optional[str] = None
    target_price: Optional[float] = None
    stop_loss: Optional[float] = None
    note: Optional[str] = None

class ResearchUpdate(BaseModel):
    title: Optional[str] = None
    section_recent: Optional[str] = None
    section_background: Optional[str] = None
    section_players: Optional[str] = None
    section_risks: Optional[str] = None
    tags: Optional[str] = None

# --- Helper Functions ---
def sync_yaml_summaries():
    summary_dir = "data/summaries"
    if not os.path.exists(summary_dir):
        os.makedirs(summary_dir)
        return
    db = SessionLocal()
    try:
        for filename in os.listdir(summary_dir):
            if filename.endswith(".yaml"):
                filepath = os.path.join(summary_dir, filename)
                with open(filepath, 'r', encoding='utf-8') as f:
                    data = yaml.safe_load(f)
                    if not data: continue
                    ticker = data.get("ticker", "").upper()
                    year = data.get("fiscal_year")
                    if not ticker or not year: continue
                    existing = db.query(CompanySummary).filter(CompanySummary.ticker == ticker, CompanySummary.fiscal_year == year).first()
                    if existing:
                        existing.company_name = data.get("company_name", existing.company_name)
                        existing.business_scope = data.get("business_scope", existing.business_scope)
                        existing.main_markets = data.get("main_markets", existing.main_markets)
                        existing.upstream = data.get("upstream", existing.upstream)
                        existing.downstream = data.get("downstream", existing.downstream)
                        existing.moat = data.get("moat", existing.moat)
                        existing.risks = data.get("risks", existing.risks)
                        existing.financial_performance = data.get("financial_performance", existing.financial_performance)
                        existing.updated_at = datetime.datetime.utcnow()
                    else:
                        db.add(CompanySummary(ticker=ticker, company_name=data.get("company_name"), fiscal_year=year, business_scope=data.get("business_scope"), main_markets=data.get("main_markets"), upstream=data.get("upstream"), downstream=data.get("downstream"), moat=data.get("moat"), risks=data.get("risks"), financial_performance=data.get("financial_performance")))
        db.commit()
    finally: db.close()

sync_yaml_summaries()

def ask_ai(prompt: str, system_msg: str = "你是一個專業助手") -> str:
    if not GROQ_API_KEY: return "AI Key not set"
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}
    payload = {
        "model": "llama-3.3-70b-versatile",
        "messages": [{"role": "system", "content": system_msg}, {"role": "user", "content": prompt}],
        "temperature": 0.2
    }
    try:
        r = requests.post(url, json=payload, headers=headers, timeout=60) # Fix 4: timeout 60
        return r.json()["choices"][0]["message"]["content"]
    except: return "AI 摘要失敗"

# --- Watchlist Endpoints ---

@app.get("/watchlist")
async def get_watchlist():
    db = SessionLocal()
    items = db.query(Watchlist).all()
    db.close()
    
    # Fix 5: Parallel fetching
    def fetch_one(item):
        try:
            t = yf.Ticker(item.symbol)
            hist = t.history(period="2d")
            if not hist.empty:
                cur = hist['Close'].iloc[-1]
                prev = hist['Close'].iloc[-2] if len(hist) > 1 else cur
                pct = ((cur - prev) / prev) * 100
                return {
                    "id": item.id, "symbol": item.symbol, "name": item.name, "group_tag": item.group_tag,
                    "target_price": item.target_price, "stop_loss": item.stop_loss, "note": item.note,
                    "current_price": round(cur, 2), "pct_change": round(pct, 2)
                }
            else:
                return {"id": item.id, "symbol": item.symbol, "name": item.name, "group_tag": item.group_tag, "current_price": 0, "pct_change": 0}
        except:
            return {"id": item.id, "symbol": item.symbol, "name": item.name, "group_tag": item.group_tag, "current_price": 0, "pct_change": 0}

    loop = asyncio.get_event_loop()
    tasks = [loop.run_in_executor(None, fetch_one, item) for item in items]
    results = await asyncio.gather(*tasks)
    return results

@app.post("/watchlist")
async def add_to_watchlist(data: WatchlistCreate):
    db = SessionLocal()
    symbol = data.symbol.upper()
    try:
        t = yf.Ticker(symbol)
        info = t.info
        if not info or 'longName' not in info:
            raise HTTPException(status_code=400, detail="Symbol not found in yfinance")
        name = info.get('longName', symbol)
        new_item = Watchlist(symbol=symbol, name=name, group_tag=data.group_tag, target_price=data.target_price, stop_loss=data.stop_loss, note=data.note)
        db.add(new_item)
        db.commit()
        db.refresh(new_item)
        return new_item
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally: db.close()

@app.patch("/watchlist/{id}")
async def update_watchlist(id: int, data: WatchlistPatch):
    db = SessionLocal()
    item = db.query(Watchlist).filter(Watchlist.id == id).first()
    if not item: raise HTTPException(status_code=404, detail="Not found")
    if data.group_tag: item.group_tag = data.group_tag
    if data.target_price is not None: item.target_price = data.target_price
    if data.stop_loss is not None: item.stop_loss = data.stop_loss
    if data.note is not None: item.note = data.note
    db.commit()
    db.refresh(item)
    db.close()
    return item

@app.delete("/watchlist/{id}")
async def delete_watchlist(id: int):
    db = SessionLocal()
    item = db.query(Watchlist).filter(Watchlist.id == id).first()
    if not item: raise HTTPException(status_code=404, detail="Not found")
    db.delete(item)
    db.commit()
    db.close()
    return {"status": "success"}

# --- Macro & Projection Helpers ---

async def get_macro_overview_data():
    if not FRED_API_KEY: return []
    from fredapi import Fred
    fred = Fred(api_key=FRED_API_KEY)
    
    db = SessionLocal()
    # Check cache (6 hours)
    recent = db.query(MacroCache).filter(MacroCache.fetched_at > datetime.datetime.utcnow() - datetime.timedelta(hours=6)).all()
    if len(recent) >= 10:
        res = []
        for r in recent:
            res.append({"key": r.indicator_key, "value": r.value, "prev": r.prev_value, "unit": r.unit, "date": r.release_date})
        db.close()
        return res

    indicators = {
        "GDP": "A191RL1Q225SBEA", "Retail Sales": "RSXFS", "Jobless Claims": "ICSA",
        "Unemployment Rate": "UNRATE", "CPI": "CPIAUCSL", "Core PCE": "PCEPILFE",
        "Fed Funds Rate": "FEDFUNDS", "Yield Curve (10Y-2Y)": "T10Y2Y",
        "HY Spread": "BAMLH0A0HYM2", "M2 Growth": "M2SL"
    }
    
    results = []
    new_db_items = []
    
    for name, code in indicators.items():
        try:
            series = fred.get_series(code)
            if series.empty: continue
            
            # Use raw values by default
            cur_val = series.iloc[-1]
            prev_val = series.iloc[-2] if len(series) > 1 else cur_val

            # Special handling for Index series (CPI, PCE, PPI) to calculate YoY%
            # If value > 20, it's likely an index (e.g., 314.07) rather than a rate (e.g., 3.2)
            if name in ["CPI", "Core PCE", "PPI"] or cur_val > 20:
                if len(series) > 12:
                    # Current YoY% = (Current / 12 months ago - 1) * 100
                    v_now = series.iloc[-1]
                    v_12m_ago = series.iloc[-13] # -13 is 12 months before the latest point
                    cur_val = ((v_now / v_12m_ago) - 1) * 100
                    
                    # Previous YoY% (for trend) = (1 month ago / 13 months ago - 1) * 100
                    if len(series) > 13:
                        v_prev = series.iloc[-2]
                        v_13m_ago = series.iloc[-14]
                        prev_val = ((v_prev / v_13m_ago) - 1) * 100
                    else:
                        prev_val = cur_val

            unit = "%" if name in ["GDP", "Unemployment Rate", "CPI", "Core PCE", "Fed Funds Rate", "Yield Curve (10Y-2Y)", "M2 Growth"] else "Bps" if name == "HY Spread" else "K"
            rel_date = series.index[-1].strftime("%Y-%m-%d")
            
            new_db_items.append(MacroCache(indicator_key=name, value=float(cur_val), prev_value=float(prev_val), unit=unit, release_date=rel_date))
            results.append({"key": name, "value": float(cur_val), "prev": float(prev_val), "unit": unit, "date": rel_date})
        except: continue
        
    # Add yfinance macro
    yf_macro = {"VIX": "^VIX", "USD Index": "DX-Y.NYB", "S&P 500": "^GSPC"}
    for name, sym in yf_macro.items():
        try:
            t = yf.Ticker(sym)
            h = t.history(period="5d")
            cur = h['Close'].iloc[-1]; prev = h['Close'].iloc[-2]
            new_db_items.append(MacroCache(indicator_key=name, value=float(cur), prev_value=float(prev), unit="pts"))
            results.append({"key": name, "value": float(cur), "prev": float(prev), "unit": "pts", "date": datetime.date.today().strftime("%Y-%m-%d")})
        except: continue
        
    # Fix 7: Atomic update cache if enough data
    if len(results) >= 5:
        db.query(MacroCache).delete()
        for item in new_db_items:
            db.add(item)
        db.commit()
    else:
        # Fallback to old cache
        cached = db.query(MacroCache).all()
        if cached:
            results = [{"key": r.indicator_key, "value": r.value, "prev": r.prev_value, "unit": r.unit, "date": r.release_date} for r in cached]

    db.close()
    return results

def calculate_recession_prob(macro_list):
    score = 0
    m = {i['key']: i for i in macro_list}
    if m.get('Yield Curve (10Y-2Y)', {}).get('value', 0) < 0: score += 20
    if m.get('Yield Curve (10Y-2Y)', {}).get('value', 0) < -0.5: score += 10
    if m.get('HY Spread', {}).get('value', 0) > 500: score += 20
    if m.get('VIX', {}).get('value', 0) > 25: score += 10
    if m.get('CPI', {}).get('value', 0) > 3.5: score += 10
    if m.get('Unemployment Rate', {}).get('value', 0) > 5.0: score += 15
    # Simplistic Trend check
    if m.get('Jobless Claims', {}).get('value', 0) > m.get('Jobless Claims', {}).get('prev', 0): score += 15
    return min(score, 100)

@app.get("/macro/overview")
async def get_macro_overview():
    data = await get_macro_overview_data()
    # Add signal lights
    for d in data:
        status = "yellow"
        v = d['value']
        k = d['key']
        if k == "Yield Curve (10Y-2Y)":
            if v > 0: status = "green"
            elif v < -0.5: status = "red"
        elif k == "CPI":
            if v < 2.5: status = "green"
            elif v > 4.0: status = "red"
        elif k == "Unemployment Rate":
            if v < 4.5: status = "green"
            elif v > 5.5: status = "red"
        elif k == "HY Spread":
            if v < 400: status = "green"
            elif v > 600: status = "red"
        elif k == "VIX":
            if v < 20: status = "green"
            elif v > 30: status = "red"
        d['status'] = status
    return data

@app.get("/macro/scenarios")
async def get_macro_scenarios():
    now_utc = datetime.datetime.utcnow()
    tw_now = now_utc + datetime.timedelta(hours=8)
    today_str = tw_now.strftime("%Y-%m-%d") if tw_now.hour >= 8 else (tw_now - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    
    db = SessionLocal()
    cached = db.query(MacroScenarioCache).filter(MacroScenarioCache.generated_date == today_str).first()
    # Invalidate cache if new fields are missing (old cache before column migration)
    if cached and cached.macro_ai_summary is not None and cached.gdp_value is not None:
        res = {
            "date": today_str,
            "quadrant": cached.regime_quadrant,
            "description": cached.regime_description,
            "recession_prob": cached.recession_probability,
            "scenarios": {
                "base": json.loads(cached.scenario_base_json),
                "bull": json.loads(cached.scenario_bull_json),
                "bear": json.loads(cached.scenario_bear_json)
            },
            "gdp_value": cached.gdp_value,
            "cpi_value": cached.cpi_value,
            "macro_ai_summary": cached.macro_ai_summary,
            "is_cached": True
        }
        db.close()
        return res
    # Delete stale/incomplete cache entry before regenerating
    if cached:
        db.delete(cached)
        db.commit()

    # Generate new
    macro_data = await get_macro_overview_data()
    prob = calculate_recession_prob(macro_data)

    # Simple Quadrant Logic
    m = {i['key']: i for i in macro_data}
    gdp_val = float(m.get('GDP', {}).get('value', 0))
    cpi_val = float(m.get('CPI', {}).get('value', 0))
    g_mom = "up" if gdp_val > 2 else "down"
    i_mom = "up" if cpi_val > 3 else "down"

    quadrant = "Expansion"
    if g_mom == "up" and i_mom == "down": quadrant = "Goldilocks (Expansion)"
    elif g_mom == "up" and i_mom == "up": quadrant = "Overheating"
    elif g_mom == "down" and i_mom == "up": quadrant = "Stagflation"
    elif g_mom == "down" and i_mom == "down": quadrant = "Recovery/Slump"

    macro_str = "\n".join([f"- {d['key']}: {d['value']} {d['unit']}" for d in macro_data])
    prompt = f"""你是資深宏觀策略分析師。以下是當前美國總體經濟指標數據：
{macro_str}

當前景氣循環定位：{quadrant}
衰退機率估算：{prob}%

請生成三個未來 12 個月的情境分析，以繁體中文回應，語氣如高盛宏觀研究報告。
嚴格以 JSON 格式返回：
{{
  "base": {{ "probability": 60, "title": "...", "description": "...", "sp500_return": "+8% ~ +12%", "key_risk": "..." }},
  "bull": {{ "probability": 25, "title": "...", "description": "...", "sp500_return": "+15% ~ +20%", "key_risk": "..." }},
  "bear": {{ "probability": 15, "title": "...", "description": "...", "sp500_return": "-15% ~ -25%", "key_risk": "..." }}
}}"""

    ai_res = ask_ai(prompt, "專業宏觀策略分析師")
    json_match = re.search(r'\{.*\}', ai_res, re.DOTALL)
    if not json_match: raise HTTPException(status_code=500, detail="AI Format Error")
    data = json.loads(json_match.group())

    # Generate AI macro commentary — analytical first, prescriptive second
    summary_prompt = f"""你是資深宏觀策略師。以下是美國當前總體經濟指標：
{macro_str}
景氣循環定位：{quadrant}，衰退機率：{prob}%

請用繁體中文，分兩層次連貫敘述（不使用條列）：
【第一層】引用至少兩個具體數據，解釋當前宏觀環境呈現何種特徵，以及形成這種狀態的原因（例如：因GDP成長動能趨緩而CPI仍維持高位，顯示經濟陷入滯脹格局）。
【第二層】基於以上宏觀環境分析，說明對資產配置與投資策略的啟示。
全文 3-4 句，130字以內，語氣如高盛宏觀研究報告，不使用條列或標題。"""
    macro_ai_summary = ask_ai(summary_prompt, "資深宏觀策略師")

    new_cache = MacroScenarioCache(
        generated_date=today_str,
        regime_quadrant=quadrant,
        regime_description=f"基於成長與通膨動能的定位，當前處於 {quadrant} 象限。",
        recession_probability=float(prob),
        scenario_base_json=json.dumps(data['base'], ensure_ascii=False),
        scenario_bull_json=json.dumps(data['bull'], ensure_ascii=False),
        scenario_bear_json=json.dumps(data['bear'], ensure_ascii=False),
        gdp_value=gdp_val,
        cpi_value=cpi_val,
        macro_ai_summary=macro_ai_summary
    )
    db.add(new_cache)
    db.commit()
    db.refresh(new_cache)

    res = {
        "date": today_str,
        "quadrant": quadrant,
        "description": new_cache.regime_description,
        "recession_prob": prob,
        "scenarios": data,
        "gdp_value": gdp_val,
        "cpi_value": cpi_val,
        "macro_ai_summary": macro_ai_summary,
        "is_cached": False,
        "generated_at": new_cache.generated_at.strftime("%H:%M")
    }
    db.close()
    return res

@app.get("/market/sp500-paths")
async def get_sp500_paths():
    cached = market_cache.get("sp500_paths")
    if cached: return cached

    scenarios_res = await get_macro_scenarios()
    scenarios = scenarios_res['scenarios']

    t = yf.Ticker("^GSPC")
    hist = t.history(period="2y")
    if hist.empty: return {"error": "No data"}

    cur_price = hist['Close'].iloc[-1]
    returns = hist['Close'].pct_change().dropna()
    mu = returns.mean()
    sigma = returns.std()

    # Monte Carlo 500 paths, 252 days - Vectorized
    n_paths = 500
    n_days = 252
    random_returns = np.random.normal(mu, sigma, size=(n_days, n_paths))
    random_returns[0, :] = 0
    price_paths = cur_price * np.cumprod(1 + random_returns, axis=0)
    sim_results = price_paths

    p10 = np.percentile(sim_results, 10, axis=1).tolist()
    p50 = np.percentile(sim_results, 50, axis=1).tolist()
    p90 = np.percentile(sim_results, 90, axis=1).tolist()
    final_dist = sim_results[-1, :].tolist()

    def parse_ret(s):
        m = re.findall(r'([+-]?\d+)%', s)
        if not m: return 0
        return sum([int(i) for i in m]) / len(m) / 100

    targets = {
        "bull": {"price": round(cur_price * (1 + parse_ret(scenarios['bull']['sp500_return'])), 0), "return": scenarios['bull']['sp500_return'], "prob": scenarios['bull']['probability']},
        "base": {"price": round(cur_price * (1 + parse_ret(scenarios['base']['sp500_return'])), 0), "return": scenarios['base']['sp500_return'], "prob": scenarios['base']['probability']},
        "bear": {"price": round(cur_price * (1 + parse_ret(scenarios['bear']['sp500_return'])), 0), "return": scenarios['bear']['sp500_return'], "prob": scenarios['bear']['probability']}
    }

    # AI one-liner commentary
    try:
        ai_oneliner = ask_ai(
            f"一句繁體中文（35字內），以資深策略師語氣，描述S&P 500目前 {round(cur_price, 0):.0f} 點的市場定位，以及基本情境12個月目標 {targets['base']['price']:.0f} 點（{scenarios['base']['sp500_return']}）的含義。",
            "美股策略師"
        )
    except:
        ai_oneliner = ""

    result = {
        "current_price": round(cur_price, 2),
        "simulation_date": datetime.date.today().strftime("%Y-%m-%d"),
        "scenario_targets": targets,
        "ai_oneliner": ai_oneliner,
        "monte_carlo": {
            "percentile_10": p10,
            "percentile_50": p50,
            "percentile_90": p90,
            "final_distribution": final_dist
        }
    }
    market_cache.set("sp500_paths", result, ttl=1800)  # 30-min cache
    return result

@app.get("/stock/river-chart/{symbol}")
async def get_river_chart(symbol: str):
    symbol = symbol.upper()
    try:
        t = yf.Ticker(symbol)
        hist = t.history(period="5y", interval="1mo")
        if hist.empty: return {"error": "No data"}

        info = t.info
        ttm_eps_current = info.get('trailingEps', 1) or 1
        cur_price = info.get('currentPrice', hist['Close'].iloc[-1])

        # --- Build historical TTM EPS timeline from quarterly earnings ---
        # Each quarter's EPS becomes "known" ~45 days after quarter end (earnings release lag)
        sorted_quarters = []  # [(announce_datetime, eps_float), ...]
        try:
            # yfinance 0.2.x: quarterly_income_stmt has 'Diluted EPS' row (dates as columns)
            q_stmt = t.quarterly_income_stmt
            if q_stmt is not None and not q_stmt.empty and 'Diluted EPS' in q_stmt.index:
                eps_row = q_stmt.loc['Diluted EPS']
                for qdate, eps_val in eps_row.items():
                    if eps_val is not None and not pd.isna(eps_val):
                        qdt = qdate.to_pydatetime().replace(tzinfo=None) if hasattr(qdate, 'to_pydatetime') else qdate
                        announce_dt = qdt + datetime.timedelta(days=45)
                        sorted_quarters.append((announce_dt, float(eps_val)))
            # Fallback: older yfinance quarterly_earnings attribute
            if not sorted_quarters:
                q_earn = getattr(t, 'quarterly_earnings', None)
                if q_earn is not None and not q_earn.empty and 'Earnings' in q_earn.columns:
                    for qdate, row in q_earn.iterrows():
                        eps_val = row['Earnings']
                        if eps_val is not None and not pd.isna(eps_val):
                            qdt = qdate.to_pydatetime().replace(tzinfo=None) if hasattr(qdate, 'to_pydatetime') else qdate
                            announce_dt = qdt + datetime.timedelta(days=45)
                            sorted_quarters.append((announce_dt, float(eps_val)))
            sorted_quarters.sort(key=lambda x: x[0])
        except Exception:
            pass

        def get_ttm_at(target_dt):
            """Rolling 4-quarter TTM EPS known at target_dt. Extrapolates if <4 quarters available."""
            known = [(d, e) for d, e in sorted_quarters if d <= target_dt]
            if len(known) >= 4:
                return sum(e for _, e in known[-4:])
            elif len(known) > 0:
                return sum(e for _, e in known) * (4.0 / len(known))
            return None

        # Historical monthly data — each point gets the TTM EPS known at that time
        hist_prices = []
        hist_pes = []
        for date, row in hist.iterrows():
            p = row['Close']
            naive_dt = date.to_pydatetime().replace(tzinfo=None) if hasattr(date, 'to_pydatetime') else date
            ttm_at = get_ttm_at(naive_dt)
            if ttm_at is None or ttm_at <= 0:
                ttm_at = ttm_eps_current  # fallback: current TTM EPS
            pe_at = round(p / ttm_at, 1) if ttm_at > 0 else 0
            hist_prices.append({
                "date": date.strftime("%Y-%m"),
                "price": round(p, 2),
                "pe": pe_at,
                "ttm_eps": round(ttm_at, 2)
            })
            if pe_at > 0:
                hist_pes.append(pe_at)

        pe_range = {
            "p10": round(np.percentile(hist_pes, 10), 1) if hist_pes else 15,
            "p50": round(np.percentile(hist_pes, 50), 1) if hist_pes else 20,
            "p90": round(np.percentile(hist_pes, 90), 1) if hist_pes else 30
        }

        # Finnhub forward EPS estimates
        estimates = {"source": "finnhub", "data": []}
        if FINNHUB_API_KEY:
            url = f"https://finnhub.io/api/v1/stock/eps-estimate?symbol={symbol}&token={FINNHUB_API_KEY}"
            res = requests.get(url).json()
            if isinstance(res, dict) and 'data' in res:
                yearly = {}
                for d in res['data']:
                    yr = datetime.datetime.strptime(d['period'], "%Y-%m-%d").year
                    if yr not in yearly: yearly[yr] = []
                    yearly[yr].append(d['epsAvg'])
                for yr in sorted(yearly.keys())[:3]:
                    estimates['data'].append({"year": yr, "eps": round(sum(yearly[yr])/len(yearly[yr]), 2)})

        return {
            "symbol": symbol,
            "name": info.get('longName', symbol),
            "current_price": round(cur_price, 2),
            "ttm_eps": round(ttm_eps_current, 2) if ttm_eps_current else 0,
            "current_pe": round(cur_price / ttm_eps_current, 1) if ttm_eps_current else 0,
            "pe_range": pe_range,
            "historical_monthly": hist_prices,
            "eps_estimates": estimates
        }
    except Exception as e: return {"error": str(e)}

# --- Calendar Endpoints ---

@app.get("/calendar/events")
async def get_calendar_events(year: int = None, month: int = None):
    now = datetime.datetime.now()
    year = year or now.year
    month = month or now.month
    
    db = SessionLocal()
    # Per-month cache: sentinel event_date stores "YYYY-MM" to detect month change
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

        # Clear only this month's data (keep other months intact)
        db.query(EconomicEvent).filter(
            EconomicEvent.event_date.like(f"{month_str_key}%")
        ).delete(synchronize_session=False)
        db.query(EconomicEvent).filter(
            EconomicEvent.source == '__sentinel__',
            EconomicEvent.event_name_zh == month_str_key
        ).delete(synchronize_session=False)
        # Sentinel row: marks fetch attempted for this month
        db.add(EconomicEvent(event_name='__sentinel__', event_name_zh=month_str_key,
                             event_date='', event_time='', importance='',
                             previous='', forecast='', actual='', source='__sentinel__'))

        today_str = datetime.date.today().isoformat()

        # Primary source: Finnhub economic calendar
        try:
            url = f"https://finnhub.io/api/v1/calendar/economic?from={from_date}&to={to_date}&token={FINNHUB_API_KEY}"
            res = requests.get(url, timeout=10).json()
            events = res.get('economicCalendar', []) if isinstance(res, dict) else []
            for e in events:
                if e.get('country', '') != 'US': continue
                impact = str(e.get('impact', '')).lower()
                if impact not in ('high', '3'): continue  # Finnhub uses 'high' or numeric 3
                name = e.get('event', '')
                name_zh = next((v for k, v in translation.items() if k in name), name)
                raw_time = e.get('time', '')  # "2026-03-12 13:30:00"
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
        except Exception:
            pass

        # Fallback: FMP economic calendar
        if FMP_API_KEY:
            try:
                url = f"https://financialmodelingprep.com/api/v3/economic_calendar?from={from_date}&to={to_date}&apikey={FMP_API_KEY}"
                res = requests.get(url, timeout=10).json()
                if isinstance(res, list):
                    for e in res:
                        if e.get('importance', '').lower() != 'high': continue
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
            except Exception:
                pass

        # Final fallback: FRED-based schedule (runs if both Finnhub and FMP returned nothing)
        fetched_count = db.query(EconomicEvent).filter(EconomicEvent.source != '__sentinel__').count()
        if fetched_count == 0:
            for e in generate_macro_schedule(year, month, fred_api_key=FRED_API_KEY):
                db.add(EconomicEvent(**{k: e[k] for k in
                    ('event_name','event_name_zh','event_date','event_time',
                     'importance','previous','forecast','actual','source')}))

        db.commit()
        cached_econ = db.query(EconomicEvent).filter(
            EconomicEvent.source != '__sentinel__',
            EconomicEvent.event_date.like(f"{month_str_key}%")
        ).all()

    # Fix 6: Earnings from Watchlist with DB Cache
    watchlist_stocks = db.query(Watchlist).all()
    month_str = f"{year}-{month:02d}"
    
    # Check if earnings cache exists for this month and is fresh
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
        # No fresh cache, fetch from Finnhub
        from_str = f"{year}-{month:02d}-01"
        to_str = (datetime.datetime(year, month, 1) + datetime.timedelta(days=31)).strftime("%Y-%m-%d")
        
        # Clear old month cache first
        db.query(EarningsEvent).filter(EarningsEvent.report_date.like(f"{month_str}%")).delete()
        
        for w in watchlist_stocks:
            try:
                url = f"https://finnhub.io/api/v1/calendar/earnings?from={from_str}&to={to_str}&symbol={w.symbol}&token={FINNHUB_API_KEY}"
                res = requests.get(url, timeout=10).json()
                if 'earningsCalendar' in res:
                    for e in res['earningsCalendar']:
                        new_ev = EarningsEvent(
                            symbol=e['symbol'], name=w.name, report_date=e['date'],
                            report_time=e.get('hour', '--'), eps_estimate=e.get('epsEstimate')
                        )
                        db.add(new_ev)
                        earnings.append({
                            "type": "earnings", "symbol": e['symbol'], "name": w.name,
                            "date": e['date'], "time": e.get('hour', '--'), "eps_estimate": e.get('epsEstimate')
                        })
            except: continue
        db.commit()
    
    econ = [{"type": "economic", "name": e.event_name_zh, "date": e.event_date, "time": e.event_time, "prev": e.previous, "forecast": e.forecast, "actual": e.actual} for e in cached_econ]
    
    db.close()
    return sorted(econ + earnings, key=lambda x: x['date'])

@app.get("/debug/finnhub-calendar")
async def debug_finnhub_calendar():
    """Debug endpoint: shows raw Finnhub economic calendar response for current month"""
    if not FINNHUB_API_KEY:
        return {"error": "FINNHUB_API_KEY not set"}
    now = datetime.datetime.now()
    from_date = f"{now.year}-{now.month:02d}-01"
    to_date   = f"{now.year}-{now.month:02d}-31"
    url = f"https://finnhub.io/api/v1/calendar/economic?from={from_date}&to={to_date}&token={FINNHUB_API_KEY}"
    try:
        res = requests.get(url, timeout=10).json()
        events = res.get('economicCalendar', []) if isinstance(res, dict) else res
        us_events = [e for e in events if isinstance(e, dict) and e.get('country') == 'US'] if isinstance(events, list) else []
        impact_values = list(set(str(e.get('impact','')) for e in us_events))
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

# --- Endpoints ---

@app.get("/", response_class=HTMLResponse)
async def read_root():
    with open("index.html", "r", encoding="utf-8") as f:
        return f.read()

@app.get("/market/daily-analysis")
async def get_daily_analysis():
    try:
        t = yf.Ticker("^DJI")
        h = t.history(period="5d")
        if h.empty: return {"analysis": "暫無市場數據"}
        h = h.dropna(subset=['Close'])
        cur = h['Close'].iloc[-1]
        prev = h['Close'].iloc[-2]
        chg = cur - prev
        pct = (chg / prev) * 100
        prompt = f"道瓊指數收在 {cur:.2f}，漲跌 {chg:.2f} ({pct:.2f}%)。請以資深策略師角度，簡要說明影響今日走勢的 2 個關鍵漲跌因素（例如通膨、利率、或大型股表現）。字數 60 字內。"
        analysis = ask_ai(prompt, "專業美股策略分析師")
        return {"price": round(cur, 2), "change": round(chg, 2), "pct": round(pct, 2), "analysis": analysis}
    except: return {"analysis": "分析生成失敗"}

@app.get("/market/ai-commentary")
async def get_ai_commentary():
    now_utc = datetime.datetime.utcnow()
    tw_now = now_utc + datetime.timedelta(hours=8)
    if tw_now.hour < 8:
        trade_date = (tw_now - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    else:
        trade_date = tw_now.strftime("%Y-%m-%d")
    
    db = SessionLocal()
    try:
        existing = db.query(DailyMarketCommentary).filter(DailyMarketCommentary.trade_date == trade_date).first()
        if existing:
            return {
                "trade_date": trade_date,
                "equity": existing.commentary_equity,
                "hedge": existing.commentary_hedge,
                "commodity": existing.commentary_commodity,
                "rates": existing.commentary_rates,
                "generated_at": existing.generated_at.strftime("%H:%M"),
                "is_cached": True
            }
        
        macro_data = await get_macro_data()
        data_str = "\n".join([f"- {m['name']}: {m['price']} ({m['pct_change']}%)" for m in macro_data])
        
        prompt = f"""你是資深美股策略分析師，以下是今日各市場指標的最新數據：
{data_str}

請針對四個主題，各生成 2~3 句繁體中文專業分析，說明「為何漲跌」以及「對投資人的意義」，
語氣如華爾街日報中文版，不要使用條列，直接敘述。

請嚴格以 JSON 格式回傳：
{{
  "equity": "...",
  "hedge": "...",
  "commodity": "...",
  "rates": "..."
}}"""
        
        ai_res_raw = ask_ai(prompt, "專業美股策略分析師")
        json_match = re.search(r'\{.*\}', ai_res_raw, re.DOTALL)
        if not json_match: raise ValueError("AI Format Error")
        data = json.loads(json_match.group())
        
        new_entry = DailyMarketCommentary(
            trade_date=trade_date,
            commentary_equity=data.get("equity", ""),
            commentary_hedge=data.get("hedge", ""),
            commentary_commodity=data.get("commodity", ""),
            commentary_rates=data.get("rates", "")
        )
        db.add(new_entry)
        db.commit()
        
        return {
            "trade_date": trade_date,
            "equity": new_entry.commentary_equity,
            "hedge": new_entry.commentary_hedge,
            "commodity": new_entry.commentary_commodity,
            "rates": new_entry.commentary_rates,
            "generated_at": new_entry.generated_at.strftime("%H:%M"),
            "is_cached": False
        }
    except Exception as e:
        return {"error": str(e)}
    finally:
        db.close()

@app.get("/market/news-enhanced")
async def get_news_enhanced():
    db = SessionLocal()
    try:
        latest = db.query(NewsCache).order_by(NewsCache.fetched_at.desc()).first()
        if latest and (datetime.datetime.utcnow() - latest.fetched_at).total_seconds() < 7200:
            all_news = db.query(NewsCache).all()
            return {
                "news": [{"source": n.source, "category": n.category, "title_original": n.title_original, "title_zh": n.title_zh, "link": n.link, "published": n.published, "published_ts": n.published_ts} for n in all_news],
                "fetched_at": latest.fetched_at.strftime("%Y-%m-%d %H:%M"),
                "from_cache": True
            }
        
        feeds = [
            ("CNBC Markets", "https://www.cnbc.com/id/10000664/device/rss/rss.html"),
            ("CNN Business", "http://rss.cnn.com/rss/money_latest.rss"),
            ("Yahoo Finance TW", "https://tw.stock.yahoo.com/rss?category=intl-markets"),
            ("鉅亨網", "https://www.cnyes.com/rss/news/cat/tw_stock"),
            ("Reuters World", "https://feeds.reuters.com/reuters/worldNews")
        ]
        
        raw_items = []
        for source_name, url in feeds:
            try:
                f = feedparser.parse(url)
                for entry in f.entries[:8]:
                    pub_ts = time.mktime(entry.published_parsed) if "published_parsed" in entry else time.time()
                    raw_items.append({
                        "source": source_name,
                        "title_original": entry.title,
                        "link": entry.link,
                        "published": entry.get("published", ""),
                        "published_ts": pub_ts
                    })
            except: continue
            
        if not raw_items: return {"news": [], "error": "No news fetched"}
        
        titles_payload = "\n".join([f"{i}: {item['title_original']}" for i, item in enumerate(raw_items)])
        prompt = f"""你是專業財經翻譯，請將以下新聞標題翻譯成繁體中文，並分類。
分類選項：market, fed, earnings, commodity, tw_asia, politics, other
請以 JSON 陣列格式回傳：[{{"index": 0, "title_zh": "...", "category": "market"}}, ...]
標題列表：
{titles_payload}"""
        
        ai_res_raw = ask_ai(prompt, "專業財經翻譯")
        json_match = re.search(r'\[.*\]', ai_res_raw, re.DOTALL)
        if not json_match: raise ValueError("AI Format Error")
        ai_data = json.loads(json_match.group())
        
        db.query(NewsCache).delete()
        fetched_at = datetime.datetime.utcnow()
        final_results = []
        
        ai_dict = {item['index']: item for item in ai_data}
        for i, item in enumerate(raw_items):
            info = ai_dict.get(i, {"title_zh": item['title_original'], "category": "other"})
            db_item = NewsCache(
                fetched_at=fetched_at,
                source=item['source'],
                category=info.get('category', 'other'),
                title_original=item['title_original'],
                title_zh=info.get('title_zh', item['title_original']),
                link=item['link'],
                published=item['published'],
                published_ts=item['published_ts']
            )
            db.add(db_item)
            final_results.append({
                "source": db_item.source, "category": db_item.category, "title_original": db_item.title_original,
                "title_zh": db_item.title_zh, "link": db_item.link, "published": db_item.published, "published_ts": db_item.published_ts
            })
            
        db.commit()
        return {"news": final_results, "fetched_at": fetched_at.strftime("%Y-%m-%d %H:%M"), "from_cache": False}
    except Exception as e:
        return {"error": str(e)}
    finally:
        db.close()

MACRO_RIBBON_UNITS = {
    "Dow Jones": "pts", "S&P 500": "pts", "Nasdaq": "pts",
    "10Y Yield": "%", "VIX": "pts", "Gold": "USD/oz", "Crude Oil": "USD/bbl"
}

@app.get("/market/macro")
async def get_macro_data():
    cached = market_cache.get("macro")
    if cached: return cached
    tickers = {"^DJI": "Dow Jones", "^GSPC": "S&P 500", "^IXIC": "Nasdaq", "^TNX": "10Y Yield", "^VIX": "VIX", "GC=F": "Gold", "CL=F": "Crude Oil"}
    results = []
    for symbol, name in tickers.items():
        try:
            t = yf.Ticker(symbol)
            h = t.history(period="5d")
            if h.empty: continue
            h = h.dropna(subset=['Close'])
            cur = h['Close'].iloc[-1]; prev = h['Close'].iloc[-2] if len(h) > 1 else cur
            pct = ((cur - prev) / prev) * 100 if prev != 0 else 0
            results.append({"symbol": symbol, "name": name, "price": round(cur, 2), "pct_change": round(pct, 2), "unit": MACRO_RIBBON_UNITS.get(name, "")})
        except: continue
    market_cache.set("macro", results)
    return results

@app.get("/stock/{ticker}/news")
async def get_stock_news(ticker: str):
    if not FINNHUB_API_KEY: return {"error": "FINNHUB_API_KEY not set"}
    to_date = datetime.date.today().strftime("%Y-%m-%d")
    from_date = (datetime.date.today() - datetime.timedelta(days=7)).strftime("%Y-%m-%d")
    url = f"https://finnhub.io/api/v1/company-news?symbol={ticker.upper()}&from={from_date}&to={to_date}&token={FINNHUB_API_KEY}"
    try:
        response = requests.get(url, timeout=10)
        news_data = response.json()
        if not isinstance(news_data, list): return {"summary": None, "articles": []}
        raw_news = news_data[:5]
        text_to_sum = "\n".join([f"{i.get('headline')}" for i in raw_news])
        ai_sum = ask_ai(f"請分析以下新聞並給出市場結論。直接列出重點：\n{text_to_sum}", "專業投資顧問")
        translated = [{"headline": i.get("headline"), "url": i.get("url"), "summary": i.get("summary")[:100] if i.get("summary") else ""} for i in raw_news]
        return {"summary": {"outlook": ai_sum}, "articles": translated}
    except: return {"summary": None, "articles": []}

@app.post("/research/generate")
async def generate_research(request: Request):
    body = await request.json()
    keyword = body.get("keyword", "").strip()
    if not keyword: raise HTTPException(status_code=400, detail="keyword required")
    db = SessionLocal()
    try:
        sources_list = []
        encoded_kw = urllib.parse.quote(keyword)
        gn_url = f"https://news.google.com/rss/search?q={encoded_kw}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
        gn_feed = feedparser.parse(gn_url)
        for entry in gn_feed.entries[:10]:
            sources_list.append({"headline": entry.title, "url": entry.link, "source_name": "Google News", "published_at": entry.get('published', '')})
        if len(keyword) >= 2 and len(keyword) <= 5 and keyword.isalpha() and FINNHUB_API_KEY:
            # Fix 1: Dynamic date for Finnhub
            today_str = datetime.date.today().strftime('%Y-%m-%d')
            from_str = (datetime.date.today() - datetime.timedelta(days=14)).strftime('%Y-%m-%d')
            fh_url = f"https://finnhub.io/api/v1/company-news?symbol={keyword.upper()}&from={from_str}&to={today_str}&token={FINNHUB_API_KEY}"
            fh_res = requests.get(fh_url, timeout=10)
            if fh_res.status_code == 200:
                for n in fh_res.json()[:10]: sources_list.append({"headline": n.get('headline'), "url": n.get('url'), "source_name": n.get('source', 'Finnhub'), "published_at": datetime.datetime.fromtimestamp(n.get('datetime', 0)).strftime('%Y-%m-%d')})
        
        existing = db.query(ResearchArticle).filter(ResearchArticle.keyword == keyword).first()
        old_sources_dict = {}
        if existing:
            old_sources = db.query(ArticleSource).filter(ArticleSource.article_id == existing.id).all()
            for s in old_sources: old_sources_dict[s.url] = {"headline": s.headline, "url": s.url, "source_name": s.source_name, "published_at": s.published_at}
        for s in sources_list: old_sources_dict[s['url']] = s
        
        final_sources = sorted(old_sources_dict.values(), key=lambda x: x['published_at'], reverse=True)[:5]
        news_text = "\n".join([f"- {s['headline']}" for s in final_sources])
        prompt = f"針對主題「{keyword}」生成結構化研究簡報。新聞：\n{news_text}\n請以 JSON 格式回傳。"
        ai_response = ask_ai(prompt, "專業投資研究員")
        json_match = re.search(r'\{.*\}', ai_response, re.DOTALL)
        if not json_match: raise ValueError("AI 回傳格式錯誤")
        data = json.loads(json_match.group())
        
        if existing:
            existing.title = data.get("title", existing.title)
            existing.section_recent = data["sections"].get("recent", "")
            existing.section_background = data["sections"].get("background", "")
            existing.section_players = data["sections"].get("players", "")
            existing.section_risks = data["sections"].get("risks", "")
            existing.updated_at = datetime.datetime.utcnow()
            article = existing
            db.query(ArticleSource).filter(ArticleSource.article_id == article.id).delete()
        else:
            article = ResearchArticle(keyword=keyword, title=data.get("title", keyword), tags=json.dumps(data.get("tags", []), ensure_ascii=False), tickers=json.dumps(data.get("tickers", []), ensure_ascii=False), section_recent=data["sections"].get("recent", ""), section_background=data["sections"].get("background", ""), section_players=data["sections"].get("players", ""), section_risks=data["sections"].get("risks", ""))
            db.add(article); db.commit(); db.refresh(article)
            
        for s in final_sources:
            db.add(ArticleSource(article_id=article.id, **s))
        db.commit()
        return {"id": article.id, "title": article.title}
    except Exception as e: db.rollback(); raise HTTPException(status_code=500, detail=str(e))
    finally: db.close()

@app.get("/research")
async def list_research(search: Optional[str] = None, tag: Optional[str] = None):
    db = SessionLocal(); query = db.query(ResearchArticle)
    if search: query = query.filter(ResearchArticle.title.contains(search))
    articles = query.order_by(ResearchArticle.updated_at.desc()).all()
    res = [{"id": a.id, "keyword": a.keyword, "title": a.title, "tags": json.loads(a.tags), "tickers": json.loads(a.tickers), "updated_at": a.updated_at} for a in articles]
    db.close(); return res

@app.get("/research/{article_id}")
async def get_research_detail(article_id: int):
    db = SessionLocal(); article = db.query(ResearchArticle).filter(ResearchArticle.id == article_id).first()
    if not article: raise HTTPException(status_code=404, detail="Not found")
    sources = db.query(ArticleSource).filter(ArticleSource.article_id == article_id).all()
    res = {"id": article.id, "title": article.title, "keyword": article.keyword, "tags": json.loads(article.tags), "tickers": json.loads(article.tickers), "section_recent": article.section_recent, "section_background": article.section_background, "section_players": article.section_players, "section_risks": article.section_risks, "sources": [{"headline": s.headline, "url": s.url, "source_name": s.source_name, "published_at": s.published_at} for s in sources]}
    db.close(); return res

@app.delete("/research/{article_id}")
async def delete_research(article_id: int):
    db = SessionLocal(); db.query(ArticleSource).filter(ArticleSource.article_id == article_id).delete(); db.query(ResearchArticle).filter(ResearchArticle.id == article_id).delete(); db.commit(); db.close()
    return {"status": "success"}

@app.get("/stock/{ticker}")
async def get_stock_info(ticker: str):
    ticker = ticker.upper()
    cached = stock_cache.get(f"info_{ticker}")
    if cached: return cached
    try:
        stock = yf.Ticker(ticker); info = stock.info
        hist_1d = stock.history(period="5d")
        if hist_1d.empty: raise HTTPException(status_code=404, detail="Ticker data not found")
        cur = hist_1d['Close'].iloc[-1]
        prev = hist_1d['Close'].iloc[-2] if len(hist_1d) > 1 else info.get('previousClose')
        if prev is None or pd.isna(prev): prev = cur
        pct = ((cur - prev) / prev) * 100 if prev != 0 else 0
        result = {"name": info.get("longName", ticker), "current_price": round(cur, 2), "change": round(cur-prev, 2), "pct_change": round(pct, 2), "currency": info.get("currency", "USD"), "market_cap": info.get("marketCap"), "pe_ratio": info.get("trailingPE"), "eps": info.get("trailingEps"), "dividend_yield": info.get("dividendYield"), "52w_high": info.get("fiftyTwoWeekHigh"), "52w_low": info.get("fiftyTwoWeekLow"), "revenue": info.get("totalRevenue")}
        stock_cache.set(f"info_{ticker}", result)
        return result
    except Exception as e: raise HTTPException(status_code=500, detail=str(e))

@app.get("/stock/{ticker}/history")
async def get_stock_history(ticker: str):
    ticker = ticker.upper()
    cached = stock_cache.get(f"hist_{ticker}")
    if cached: return cached
    try:
        stock = yf.Ticker(ticker); hist = stock.history(period="6mo", interval="1d")
        if hist.empty: raise HTTPException(status_code=404, detail="No history found")
        hist = hist.dropna(subset=['Close'])
        hist['MA5'] = hist['Close'].rolling(window=5).mean()
        hist['MA20'] = hist['Close'].rolling(window=20).mean()
        hist['MA60'] = hist['Close'].rolling(window=60).mean()
        data = []
        for date, row in hist.iterrows():
            d = {
                "time": int(date.timestamp()),
                "open": row["Open"], "high": row["High"], "low": row["Low"], "close": row["Close"],
                "volume": int(row["Volume"]),
                "ma5": row["MA5"] if not pd.isna(row["MA5"]) else None,
                "ma20": row["MA20"] if not pd.isna(row["MA20"]) else None,
                "ma60": row["MA60"] if not pd.isna(row["MA60"]) else None
            }
            data.append(d)
        stock_cache.set(f"hist_{ticker}", data)
        return data
    except Exception as e: raise HTTPException(status_code=500, detail=str(e))

@app.get("/stock/{ticker}/summary")
async def get_company_summary(ticker: str):
    db = SessionLocal()
    summary = db.query(CompanySummary).filter(CompanySummary.ticker == ticker.upper()).order_by(CompanySummary.fiscal_year.desc()).first()
    db.close()
    if not summary: return {"has_data": False}
    return {"has_data": True, "business_scope": summary.business_scope, "moat": summary.moat, "risks": summary.risks, "financial_performance": summary.financial_performance, "fiscal_year": summary.fiscal_year}

COMMODITY_UNITS_MAP = {
    "Gold": "USD/oz", "Crude Oil": "USD/bbl", "Copper": "USD/lb",
    "Wheat": "USD/bu", "Corn": "USD/bu", "Bitcoin": "USD",
    "10Y Yield": "%", "USD Index": "pts", "VIX": "pts",
    "3M T-Bill": "%", "5Y Yield": "%", "30Y Yield": "%", "Yield Curve (10Y-3M)": "bps"
}

@app.get("/market/commodities")
async def get_commodity_trends():
    cached = market_cache.get("commodities")
    if cached: return cached
    tickers = {"GC=F": "Gold", "CL=F": "Crude Oil", "HG=F": "Copper", "BTC-USD": "Bitcoin", "ZW=F": "Wheat", "ZC=F": "Corn", "XLK": "Technology (XLK)", "XLF": "Financials (XLF)", "XLV": "Healthcare (XLV)", "XLE": "Energy (XLE)", "XLY": "Consumer Disc (XLY)", "XLP": "Consumer Staples (XLP)", "XLI": "Industrials (XLI)", "XLU": "Utilities (XLU)", "XLB": "Materials (XLB)", "XLRE": "Real Estate (XLRE)", "XLC": "Comm Services (XLC)", "^TNX": "10Y Yield", "DX-Y.NYB": "USD Index", "^VIX": "VIX", "^IRX": "3M T-Bill", "^FVX": "5Y Yield", "^TYX": "30Y Yield"}
    results = {}; temp_prices = {}
    for symbol, name in tickers.items():
        try:
            stock = yf.Ticker(symbol); hist = stock.history(period="1mo")
            if hist.empty: continue
            hist = hist.dropna(subset=['Close'])
            cur = hist['Close'].iloc[-1]; prev = hist['Close'].iloc[-2]; pct = ((cur - prev) / prev) * 100
            prices = [{"t": date.strftime("%Y-%m-%d"), "v": round(val, 2)} for date, val in hist['Close'].items()]
            results[name] = {"current_price": round(cur, 2), "pct_change": round(pct, 2), "history": prices, "unit": COMMODITY_UNITS_MAP.get(name, "")}
            temp_prices[symbol] = cur
        except: continue
    if "^TNX" in temp_prices and "^IRX" in temp_prices:
        results["Yield Curve (10Y-3M)"] = {"current_price": round(temp_prices["^TNX"] - temp_prices["^IRX"], 3), "pct_change": 0, "history": [], "unit": "bps"}
    market_cache.set("commodities", results)
    return results

@app.post("/notes")
async def create_note(note: NoteCreate):
    db = SessionLocal()
    db_note = Note(ticker=note.ticker.upper(), title=note.title, content=note.content, created_at=datetime.datetime.utcnow())
    db.add(db_note)
    db.commit(); db.refresh(db_note); db.close()
    return db_note

@app.get("/notes")
async def list_notes(ticker: Optional[str] = None):
    db = SessionLocal()
    query = db.query(Note)
    if ticker: query = query.filter(Note.ticker == ticker.upper())
    res = query.order_by(Note.created_at.desc()).all()
    db.close(); return res

@app.put("/notes/{note_id}")
async def update_note(note_id: int, note: NoteCreate):
    db = SessionLocal()
    db_note = db.query(Note).filter(Note.id == note_id).first()
    if not db_note: raise HTTPException(status_code=404, detail="Note not found")
    db_note.ticker = note.ticker.upper()
    db_note.title = note.title
    db_note.content = note.content
    db.commit(); db.refresh(db_note); db.close()
    return db_note

@app.delete("/notes/{note_id}")
async def delete_note(note_id: int):
    db = SessionLocal(); db_note = db.query(Note).filter(Note.id == note_id).first()
    if not db_note: raise HTTPException(status_code=404, detail="Note not found")
    db.delete(db_note); db.commit(); db.close()
    return {"status": "success"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
