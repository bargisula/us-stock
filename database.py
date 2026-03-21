import datetime
from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime, Float
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

DATABASE_URL = "sqlite:///./notes.db"
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


class Note(Base):
    __tablename__ = "notes"
    id = Column(Integer, primary_key=True, index=True)
    ticker = Column(String, index=True)
    title = Column(String, nullable=True)
    content = Column(Text)
    created_at = Column(DateTime, default=datetime.datetime.utcnow)


class Watchlist(Base):
    __tablename__ = "watchlist"
    id = Column(Integer, primary_key=True, index=True)
    symbol = Column(String, unique=True, index=True)
    name = Column(String)
    group_tag = Column(String, default="觀察中")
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
    generated_date = Column(String, index=True)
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
    tags = Column(String)
    tickers = Column(String)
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
    trade_date = Column(String, index=True)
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


class BuffettReport(Base):
    __tablename__ = "buffett_reports"
    id           = Column(Integer, primary_key=True, index=True)
    symbol       = Column(String, index=True)
    company_name = Column(String)
    generated_at = Column(DateTime, default=datetime.datetime.utcnow)
    wacc         = Column(Float)
    g1           = Column(Float)
    g2           = Column(Float)
    price        = Column(Float, nullable=True)
    safety_margin = Column(Float, nullable=True)
    signal       = Column(String, nullable=True)   # ✓買入/△留意/─合理/✕高估
    # ── Eight sections (JSON text) ──────────────────────────────────────────
    overview     = Column(Text, nullable=True)     # 公司概覽
    industry     = Column(Text, nullable=True)     # 產業趨勢 PEST+五力
    financials   = Column(Text, nullable=True)     # 財務分析（structured JSON）
    moat         = Column(Text, nullable=True)     # 護城河
    growth       = Column(Text, nullable=True)     # 成長性
    valuation    = Column(Text, nullable=True)     # 估值
    risks        = Column(Text, nullable=True)     # 風險因子
    conclusion   = Column(Text, nullable=True)     # 投資結論
