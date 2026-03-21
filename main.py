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
    DailyMarketCommentary, NewsCache, BuffettReport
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

from routers import stock, macro, market, calendar, ai_routes, buffett, dalio, crisis, news_intel, report, sector_hf, invest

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

# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
