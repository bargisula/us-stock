import os
import datetime
import yaml
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# Import shared DB (creates engine, SessionLocal, Base, all models)
# ---------------------------------------------------------------------------
from database import (
    Base, engine, SessionLocal,
    Note, Watchlist, MacroCache, MacroScenarioCache, EconomicEvent,
    EarningsEvent, CompanySummary, ResearchArticle, ArticleSource,
    DailyMarketCommentary, NewsCache, BuffettReport,
    ValuationScore, ValuationSignal, ValuationNews,
    CapitalFlowSnapshot,
)

# ---------------------------------------------------------------------------
# Database migration (run once on startup to add missing columns/tables)
# ---------------------------------------------------------------------------

def migrate_db():
    import sqlite3
    try:
        conn = sqlite3.connect("notes.db")
        cursor = conn.cursor()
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
        try: cursor.execute("ALTER TABLE valuation_scores ADD COLUMN insight TEXT")
        except: pass
        try: cursor.execute("ALTER TABLE valuation_scores ADD COLUMN potential_price TEXT")
        except: pass
        # capital_flow_snapshots table
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='capital_flow_snapshots'")
        if not cursor.fetchone():
            Base.metadata.tables['capital_flow_snapshots'].create(engine)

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

        try: cursor.execute("DELETE FROM macro_cache")
        except: pass

        try: cursor.execute("DELETE FROM economic_events WHERE source = '__sentinel__' OR event_name = '__sentinel__'")
        except: pass
        conn.commit()
        conn.close()
    except: pass


migrate_db()
Base.metadata.create_all(bind=engine)

# ---------------------------------------------------------------------------
# Sync YAML company summaries into DB on startup
# ---------------------------------------------------------------------------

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
                    existing = db.query(CompanySummary).filter(
                        CompanySummary.ticker == ticker,
                        CompanySummary.fiscal_year == year
                    ).first()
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
                        db.add(CompanySummary(
                            ticker=ticker,
                            company_name=data.get("company_name"),
                            fiscal_year=year,
                            business_scope=data.get("business_scope"),
                            main_markets=data.get("main_markets"),
                            upstream=data.get("upstream"),
                            downstream=data.get("downstream"),
                            moat=data.get("moat"),
                            risks=data.get("risks"),
                            financial_performance=data.get("financial_performance")
                        ))
        db.commit()
    finally:
        db.close()


sync_yaml_summaries()

# ---------------------------------------------------------------------------
# FastAPI app + CORS
# ---------------------------------------------------------------------------

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Include routers
# ---------------------------------------------------------------------------

from routers import stock, macro, market, calendar, ai_routes, buffett, dalio, crisis, news_intel, report, sector_hf, invest, screener, scenario, capital_flow, compass
from routers import valuation as valuation_router

app.include_router(stock.router)
app.include_router(macro.router)
app.include_router(market.router)
app.include_router(calendar.router)
app.include_router(ai_routes.router)
app.include_router(buffett.router)
app.include_router(dalio.router)
app.include_router(crisis.router)
app.include_router(news_intel.router)
app.include_router(report.router)
app.include_router(sector_hf.router)
app.include_router(invest.router)
app.include_router(valuation_router.router)
app.include_router(screener.router)
app.include_router(scenario.router)
app.include_router(capital_flow.router)
app.include_router(compass.router)

# ---------------------------------------------------------------------------
# Scheduler：每日凌晨 01:00 ET 自動跑所有公司估值
# ---------------------------------------------------------------------------

import logging
_sched_logger = logging.getLogger("valuation_scheduler")

try:
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
    import pytz

    def _daily_valuation_job():
        from routers.valuation_engine import SUPPORTED_TICKERS, run_valuation
        _sched_logger.info("daily valuation job started")
        for t in SUPPORTED_TICKERS:
            try:
                result = run_valuation(t)
                _sched_logger.info("valuation %s → score=%s", t, result.get("score"))
            except Exception as e:
                _sched_logger.error("valuation %s failed: %s", t, e)

    _scheduler = BackgroundScheduler(timezone=pytz.utc)
    # 01:00 ET = 06:00 UTC（非夏令時）；用 06:05 以防萬一
    _scheduler.add_job(
        _daily_valuation_job,
        CronTrigger(hour=6, minute=5, timezone=pytz.timezone("America/New_York")),
        id="daily_valuation",
        replace_existing=True,
    )
    # 22:00 台灣時間 = 14:00 UTC，美股收盤後約 1 小時
    def _daily_capital_flow_job():
        from routers.capital_flow import run_daily_capital_flow
        try:
            result = run_daily_capital_flow()
            _sched_logger.info("capital_flow job done: %s", result)
        except Exception as e:
            _sched_logger.error("capital_flow job failed: %s", e)

    _scheduler.add_job(
        _daily_capital_flow_job,
        CronTrigger(hour=14, minute=0, timezone=pytz.utc),
        id="daily_capital_flow",
        replace_existing=True,
    )
    _scheduler.start()
    _sched_logger.info("valuation + capital_flow schedulers started")
except ImportError:
    _sched_logger.warning(
        "APScheduler / pytz not installed；每日自動估值已停用。"
        "請執行: pip install apscheduler pytz"
    )

# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
