import datetime
import json
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
import feedparser
import numpy as np
import yfinance as yf
from fastapi import APIRouter
from utils.cache import market_cache
from utils.ai_helpers import ask_ai

router = APIRouter()

MACRO_RIBBON_UNITS = {
    "Dow Jones": "pts", "S&P 500": "pts", "Nasdaq": "pts",
    "10Y Yield": "%", "VIX": "pts", "Gold": "USD/oz", "Crude Oil": "USD/bbl"
}

COMMODITY_UNITS_MAP = {
    "Gold": "USD/oz", "Crude Oil": "USD/bbl", "Copper": "USD/lb",
    "Wheat": "USD/bu", "Corn": "USD/bu", "Bitcoin": "USD",
    "10Y Yield": "%", "USD Index": "pts", "VIX": "pts",
    "3M T-Bill": "%", "5Y Yield": "%", "30Y Yield": "%", "Yield Curve (10Y-3M)": "bps"
}


# ---------------------------------------------------------------------------
# GET /market/macro
# ---------------------------------------------------------------------------

@router.get("/market/macro")
async def get_macro_data():
    cached = market_cache.get("macro")
    if cached:
        return cached
    tickers = {
        "^DJI": "Dow Jones", "^GSPC": "S&P 500", "^IXIC": "Nasdaq",
        "^TNX": "10Y Yield", "^VIX": "VIX", "GC=F": "Gold", "CL=F": "Crude Oil"
    }
    results = []
    try:
        symbols_str = " ".join(tickers.keys())
        df = yf.download(symbols_str, period="5d", auto_adjust=True, progress=False)
        close_df = df["Close"]  # DataFrame: rows=dates, cols=symbols
        for symbol, name in tickers.items():
            try:
                col = close_df[symbol].dropna()
                if len(col) < 2:
                    continue
                cur = float(col.iloc[-1])
                prev = float(col.iloc[-2])
                pct = ((cur - prev) / prev) * 100 if prev != 0 else 0
                results.append({
                    "symbol": symbol, "name": name,
                    "price": round(cur, 2), "pct_change": round(pct, 2),
                    "unit": MACRO_RIBBON_UNITS.get(name, "")
                })
            except Exception:
                continue
    except Exception:
        pass
    market_cache.set("macro", results)
    return results


# ---------------------------------------------------------------------------
# GET /market/sp500-paths
# ---------------------------------------------------------------------------

@router.get("/market/sp500-paths")
async def get_sp500_paths():
    cached = market_cache.get("sp500_paths")
    if cached:
        return cached

    # Import get_macro_scenarios from macro router to avoid circular dependency
    from routers.macro import get_macro_scenarios
    scenarios_res = await get_macro_scenarios()
    scenarios = scenarios_res['scenarios']

    t = yf.Ticker("^GSPC")
    hist = t.history(period="2y")
    if hist.empty:
        return {"error": "No data"}

    cur_price = hist['Close'].iloc[-1]
    returns = hist['Close'].pct_change().dropna()
    mu = returns.mean()
    sigma = returns.std()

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
        if not m:
            return 0
        return sum([int(i) for i in m]) / len(m) / 100

    targets = {
        "bull": {"price": round(cur_price * (1 + parse_ret(scenarios['bull']['sp500_return'])), 0), "return": scenarios['bull']['sp500_return'], "prob": scenarios['bull']['probability']},
        "base": {"price": round(cur_price * (1 + parse_ret(scenarios['base']['sp500_return'])), 0), "return": scenarios['base']['sp500_return'], "prob": scenarios['base']['probability']},
        "bear": {"price": round(cur_price * (1 + parse_ret(scenarios['bear']['sp500_return'])), 0), "return": scenarios['bear']['sp500_return'], "prob": scenarios['bear']['probability']}
    }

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
    market_cache.set("sp500_paths", result, ttl=1800)
    return result


# ---------------------------------------------------------------------------
# GET /market/daily-analysis
# ---------------------------------------------------------------------------

@router.get("/market/daily-analysis")
async def get_daily_analysis():
    try:
        t = yf.Ticker("^DJI")
        h = t.history(period="5d")
        if h.empty:
            return {"analysis": "暫無市場數據"}
        h = h.dropna(subset=['Close'])
        cur = h['Close'].iloc[-1]
        prev = h['Close'].iloc[-2]
        chg = cur - prev
        pct = (chg / prev) * 100
        prompt = f"道瓊指數收在 {cur:.2f}，漲跌 {chg:.2f} ({pct:.2f}%)。請以資深策略師角度，簡要說明影響今日走勢的 2 個關鍵漲跌因素（例如通膨、利率、或大型股表現）。字數 60 字內。"
        analysis = ask_ai(prompt, "專業美股策略分析師")
        return {"price": round(cur, 2), "change": round(chg, 2), "pct": round(pct, 2), "analysis": analysis}
    except:
        return {"analysis": "分析生成失敗"}


# ---------------------------------------------------------------------------
# GET /market/ai-commentary
# ---------------------------------------------------------------------------

@router.get("/market/ai-commentary")
async def get_ai_commentary():
    from database import SessionLocal, DailyMarketCommentary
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
        if not json_match:
            raise ValueError("AI Format Error")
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


# ---------------------------------------------------------------------------
# GET /market/news-enhanced
# ---------------------------------------------------------------------------

@router.get("/market/news-enhanced")
async def get_news_enhanced():
    from database import SessionLocal, NewsCache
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
            except:
                continue

        if not raw_items:
            return {"news": [], "error": "No news fetched"}

        titles_payload = "\n".join([f"{i}: {item['title_original']}" for i, item in enumerate(raw_items)])
        prompt = f"""你是專業財經翻譯，請將以下新聞標題翻譯成繁體中文，並分類。
分類選項：market, fed, earnings, commodity, tw_asia, politics, other
請以 JSON 陣列格式回傳：[{{"index": 0, "title_zh": "...", "category": "market"}}, ...]
標題列表：
{titles_payload}"""

        ai_res_raw = ask_ai(prompt, "專業財經翻譯")
        json_match = re.search(r'\[.*\]', ai_res_raw, re.DOTALL)
        if not json_match:
            raise ValueError("AI Format Error")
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
                "source": db_item.source, "category": db_item.category,
                "title_original": db_item.title_original, "title_zh": db_item.title_zh,
                "link": db_item.link, "published": db_item.published, "published_ts": db_item.published_ts
            })

        db.commit()
        return {"news": final_results, "fetched_at": fetched_at.strftime("%Y-%m-%d %H:%M"), "from_cache": False}
    except Exception as e:
        return {"error": str(e)}
    finally:
        db.close()


# ---------------------------------------------------------------------------
# GET /market/commodities
# ---------------------------------------------------------------------------

@router.get("/market/commodities")
async def get_commodity_trends():
    cached = market_cache.get("commodities")
    if cached:
        return cached
    tickers = {
        "GC=F": "Gold", "CL=F": "Crude Oil", "HG=F": "Copper", "BTC-USD": "Bitcoin",
        "ZW=F": "Wheat", "ZC=F": "Corn",
        "XLK": "Technology (XLK)", "XLF": "Financials (XLF)", "XLV": "Healthcare (XLV)",
        "XLE": "Energy (XLE)", "XLY": "Consumer Disc (XLY)", "XLP": "Consumer Staples (XLP)",
        "XLI": "Industrials (XLI)", "XLU": "Utilities (XLU)", "XLB": "Materials (XLB)",
        "XLRE": "Real Estate (XLRE)", "XLC": "Comm Services (XLC)",
        "^TNX": "10Y Yield", "DX-Y.NYB": "USD Index", "^VIX": "VIX",
        "^IRX": "3M T-Bill", "^FVX": "5Y Yield", "^TYX": "30Y Yield"
    }
    results = {}
    temp_prices = {}
    try:
        symbols_str = " ".join(tickers.keys())
        df = yf.download(symbols_str, period="1mo", auto_adjust=True, progress=False)
        close_df = df["Close"]  # DataFrame: rows=dates, cols=symbols
        for symbol, name in tickers.items():
            try:
                col = close_df[symbol].dropna()
                if len(col) < 2:
                    continue
                cur = float(col.iloc[-1])
                prev = float(col.iloc[-2])
                pct = ((cur - prev) / prev) * 100
                prices = [{"t": d.strftime("%Y-%m-%d"), "v": round(float(v), 2)} for d, v in col.items()]
                results[name] = {
                    "current_price": round(cur, 2),
                    "pct_change": round(pct, 2),
                    "history": prices,
                    "unit": COMMODITY_UNITS_MAP.get(name, "")
                }
                temp_prices[symbol] = cur
            except Exception:
                continue
    except Exception:
        pass
    if "^TNX" in temp_prices and "^IRX" in temp_prices:
        results["Yield Curve (10Y-3M)"] = {
            "current_price": round(temp_prices["^TNX"] - temp_prices["^IRX"], 3),
            "pct_change": 0, "history": [], "unit": "bps"
        }
    market_cache.set("commodities", results)
    return results


# ── Sector Map ──────────────────────────────────────────────────────────────

@router.get("/market/sectors")
async def get_sectors(period: str = "1D"):
    cached = market_cache.get(f"sectors_{period}")
    if cached: return cached

    SECTOR_ETFS = {
        "XLK":  ("Technology",            "科技"),
        "XLF":  ("Financial Services",    "金融"),
        "XLV":  ("Healthcare",            "醫療"),
        "XLY":  ("Consumer Cyclical",     "非必需消費"),
        "XLI":  ("Industrials",           "工業"),
        "XLC":  ("Communication Services","通訊"),
        "XLP":  ("Consumer Defensive",    "必需消費"),
        "XLE":  ("Energy",                "能源"),
        "XLB":  ("Basic Materials",       "原物料"),
        "XLRE": ("Real Estate",           "房地產"),
        "XLU":  ("Utilities",             "公用事業"),
    }
    period_map = {"1D": "5d", "5D": "1mo", "1M": "3mo"}
    yf_period = period_map.get(period, "5d")

    results = []
    try:
        symbols_str = " ".join(SECTOR_ETFS.keys())
        df = yf.download(symbols_str, period=yf_period, auto_adjust=True, progress=False)
        close_df = df["Close"]  # DataFrame: rows=dates, cols=ETF symbols
        for etf, (sector_en, sector_zh) in SECTOR_ETFS.items():
            try:
                col = close_df[etf].dropna()
                if len(col) < 2:
                    continue
                if period == "1D":
                    pct = (col.iloc[-1] / col.iloc[-2] - 1) * 100
                else:
                    pct = (col.iloc[-1] / col.iloc[0] - 1) * 100
                results.append({
                    "sector": sector_en, "sector_zh": sector_zh,
                    "change_pct": round(float(pct), 2)
                })
            except Exception:
                continue
    except Exception:
        pass

    market_cache.set(f"sectors_{period}", results, ttl=1800)
    return results


def _fetch_one_stock(symbol: str):
    """Fetch 5-day history for a single stock. Returns dict or None."""
    try:
        hist = yf.Ticker(symbol).history(period="5d")
        if hist.empty or len(hist) < 2:
            return None
        price = round(float(hist['Close'].iloc[-1]), 2)
        change_1d = round(float((hist['Close'].iloc[-1] / hist['Close'].iloc[-2] - 1) * 100), 2)
        return {"symbol": symbol, "name": symbol, "change_1d": change_1d, "price": price}
    except Exception:
        return None


@router.get("/market/sector-stocks/{sector_name}")
async def get_sector_stocks(sector_name: str):
    sector_name = urllib.parse.unquote(sector_name)
    cached = market_cache.get(f"sector_stocks_{sector_name}")
    if cached: return cached

    SECTOR_STOCK_MAP = {
        "Technology":             ["AAPL","MSFT","NVDA","AVGO","AMD","ORCL","CRM","INTC","QCOM","TXN","AMAT","MU","NOW","ADI","KLAC"],
        "Financial Services":     ["BRK-B","JPM","V","MA","BAC","WFC","GS","MS","AXP","BLK","SCHW","C","USB","PNC","TFC"],
        "Healthcare":             ["LLY","UNH","JNJ","ABBV","MRK","TMO","ABT","DHR","BMY","AMGN","PFE","MDT","SYK","ISRG","VRTX"],
        "Consumer Cyclical":      ["AMZN","TSLA","HD","MCD","NKE","LOW","SBUX","TJX","BKNG","CMG","F","GM","ABNB","MAR","YUM"],
        "Industrials":            ["CAT","GE","RTX","HON","UPS","BA","LMT","DE","MMM","ETN","EMR","ITW","PH","GD","FDX"],
        "Communication Services": ["META","GOOGL","NFLX","DIS","CMCSA","T","VZ","TMUS","EA","TTWO","WBD","FOXA","PARA","OMC","IPG"],
        "Consumer Defensive":     ["WMT","PG","KO","PEP","COST","PM","MO","MDLZ","CL","KHC","STZ","GIS","HSY","K","SJM"],
        "Energy":                 ["XOM","CVX","COP","SLB","EOG","MPC","PSX","VLO","PXD","OXY","KMI","WMB","DVN","HAL","BKR"],
        "Basic Materials":        ["LIN","APD","SHW","ECL","NEM","FCX","NUE","ALB","PPG","VMC","MLM","CF","MOS","ATI","AA"],
        "Real Estate":            ["PLD","AMT","EQIX","CCI","PSA","WELL","DLR","O","SPG","AVB","EQR","VTR","ARE","BXP","ESS"],
        "Utilities":              ["NEE","SO","DUK","AEP","SRE","EXC","XEL","PCG","WEC","ES","ED","ETR","FE","PPL","CMS"],
    }

    symbols = SECTOR_STOCK_MAP.get(sector_name, [])
    if not symbols:
        return {"error": f"Unknown sector: {sector_name}"}

    stock_results = []
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = {executor.submit(_fetch_one_stock, s): s for s in symbols}
        for future in as_completed(futures):
            result = future.result()
            if result:
                stock_results.append(result)

    stock_results.sort(key=lambda x: x["change_1d"], reverse=True)
    avg_change = round(sum(s["change_1d"] for s in stock_results) / len(stock_results), 2) if stock_results else 0
    res = {"sector": sector_name, "sector_avg": avg_change, "stocks": stock_results}
    market_cache.set(f"sector_stocks_{sector_name}", res, ttl=1800)
    return res


# ---------------------------------------------------------------------------
# GET /market/ai-industry-news
# ---------------------------------------------------------------------------

AI_TICKERS = ["NVDA", "MSFT", "GOOGL", "META", "ORCL", "AMD", "TSM", "AVGO"]
AI_KEYWORDS = [
    "AI", "artificial intelligence", "LLM", "GPU", "data center", "inference",
    "OpenAI", "Anthropic", "Gemini", "ChatGPT", "Claude",
    "Sam Altman", "Jensen Huang", "Sundar Pichai", "Zuckerberg", "Altman",
    "AGI", "machine learning", "neural", "semiconductor", "chip", "model",
    "Nvidia", "Microsoft AI", "Google AI", "Meta AI"
]

@router.get("/market/ai-industry-news")
async def get_ai_industry_news():
    """AI industry news: companies, CEOs, thought leaders"""
    cached = market_cache.get("ai_industry_news")
    if cached:
        return cached

    all_news = []
    for ticker in AI_TICKERS[:6]:  # limit to avoid slowness
        try:
            t = yf.Ticker(ticker)
            news_list = t.news or []
            for n in news_list[:5]:
                content = n.get("content", {}) or {}
                title = content.get("title", "") or n.get("title", "")
                if not title:
                    continue
                # Only keep AI-relevant news
                if not any(kw.lower() in title.lower() for kw in AI_KEYWORDS):
                    continue
                pub_raw = content.get("pubDate", "") or ""
                pub = str(pub_raw)[:10] if pub_raw else ""
                provider = content.get("provider", {}) or {}
                source = provider.get("displayName", ticker) if isinstance(provider, dict) else ticker
                url_obj = content.get("canonicalUrl", {}) or {}
                url = url_obj.get("url", "#") if isinstance(url_obj, dict) else "#"
                ts = content.get("pubDate", 0) or 0
                all_news.append({
                    "title": title,
                    "source": source,
                    "url": url,
                    "pub": pub,
                    "ticker": ticker,
                    "ts": str(ts)
                })
        except Exception:
            continue

    # Deduplicate by title, sort by timestamp desc, take top 12
    seen, unique = set(), []
    for n in all_news:
        if n["title"] not in seen:
            seen.add(n["title"])
            unique.append(n)

    unique.sort(key=lambda x: x["ts"], reverse=True)
    top = unique[:12]

    # Batch translate all titles to Traditional Chinese
    if top:
        import re as _re
        titles_en = [n["title"] for n in top]
        prompt = (
            "請將以下新聞標題逐一翻譯成繁體中文，保留公司名稱/人名原文。\n"
            "只輸出翻譯結果，每行格式：序號. 中文標題\n\n" +
            "\n".join(f"{i+1}. {t}" for i, t in enumerate(titles_en))
        )
        try:
            resp = ask_ai(prompt, "財經翻譯專家") or ""
            zh_map = {}
            for line in resp.splitlines():
                m = _re.match(r"^(\d+)[\.、]\s*(.+)", line.strip())
                if m:
                    zh_map[int(m.group(1)) - 1] = m.group(2).strip()
            for i, n in enumerate(top):
                n["title_zh"] = zh_map.get(i, n["title"])
        except Exception:
            for n in top:
                n["title_zh"] = n["title"]

    result = {
        "news": top,
        "fetched_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    }
    market_cache.set("ai_industry_news", result, ttl=1800)
    return result
