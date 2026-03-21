import os
import datetime
import traceback
import requests
import pandas as pd
import numpy as np
import yfinance as yf
from fastapi import APIRouter, HTTPException
from utils.cache import stock_cache
from utils.ai_helpers import ask_ai

FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY")

router = APIRouter()


# ---------------------------------------------------------------------------
# /stock/factor-radar/{symbol}
# ---------------------------------------------------------------------------

@router.get("/stock/factor-radar/{symbol}")
async def get_factor_radar(symbol: str):
    symbol = symbol.upper()
    cached = stock_cache.get(f"radar_{symbol}")
    if cached:
        return cached

    try:
        ticker = yf.Ticker(symbol)
        info = ticker.info
        hist = ticker.history(period="1y")
        if hist.empty:
            raise ValueError("No history")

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


# ---------------------------------------------------------------------------
# /stock/river-chart/{symbol}
# ---------------------------------------------------------------------------

@router.get("/stock/river-chart/{symbol}")
async def get_river_chart(symbol: str):
    symbol = symbol.upper()
    try:
        t = yf.Ticker(symbol)
        hist = t.history(period="5y", interval="1mo")
        if hist.empty:
            return {"error": "No data"}

        info = t.info
        ttm_eps_current = info.get('trailingEps', 1) or 1
        cur_price = info.get('currentPrice', hist['Close'].iloc[-1])

        # --- Build historical TTM EPS timeline from quarterly earnings ---
        sorted_quarters = []  # [(announce_datetime, eps_float), ...]
        try:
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
                    if yr not in yearly:
                        yearly[yr] = []
                    yearly[yr].append(d['epsAvg'])
                for yr in sorted(yearly.keys())[:3]:
                    estimates['data'].append({"year": yr, "eps": round(sum(yearly[yr]) / len(yearly[yr]), 2)})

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
    except Exception as e:
        return {"error": str(e)}


# ---------------------------------------------------------------------------
# /stock/{ticker}/news
# ---------------------------------------------------------------------------

@router.get("/stock/{ticker}/news")
async def get_stock_news(ticker: str):
    if not FINNHUB_API_KEY:
        return {"error": "FINNHUB_API_KEY not set"}
    to_date = datetime.date.today().strftime("%Y-%m-%d")
    from_date = (datetime.date.today() - datetime.timedelta(days=7)).strftime("%Y-%m-%d")
    url = f"https://finnhub.io/api/v1/company-news?symbol={ticker.upper()}&from={from_date}&to={to_date}&token={FINNHUB_API_KEY}"
    try:
        response = requests.get(url, timeout=10)
        news_data = response.json()
        if not isinstance(news_data, list):
            return {"summary": None, "articles": []}
        raw_news = news_data[:5]
        headlines_en = [i.get("headline","") for i in raw_news]
        text_to_sum = "\n".join(headlines_en)
        # Single AI call: translate + summarize together
        combined_prompt = (
            f"以下是 {ticker.upper()} 最新新聞標題（英文）：\n" +
            "\n".join(f"{idx+1}. {h}" for idx, h in enumerate(headlines_en)) +
            "\n\n請做兩件事：\n"
            "A) 將每條標題翻譯成繁體中文，格式：1. 中文標題\n2. ...\n"
            "B) 在最後用一段話（以 [結論] 開頭）給出市場觀點結論。"
        )
        ai_resp = ask_ai(combined_prompt, "專業投資顧問")
        # Parse translations
        zh_lines = {}
        for line in (ai_resp or "").splitlines():
            import re
            m = re.match(r"^(\d+)[\.、]\s*(.+)", line.strip())
            if m:
                idx = int(m.group(1)) - 1
                zh_lines[idx] = m.group(2).strip()
        # Extract conclusion
        conclusion = ""
        for line in (ai_resp or "").splitlines():
            if "[結論]" in line or "結論" in line:
                conclusion = line.replace("[結論]","").strip(" ：:").strip()
                break
        if not conclusion:
            conclusion = ai_resp.split("\n")[-1] if ai_resp else "AI 解析生成中..."
        articles = []
        for idx, item in enumerate(raw_news):
            articles.append({
                "headline": zh_lines.get(idx, item.get("headline","")),
                "headline_en": item.get("headline",""),
                "url": item.get("url",""),
                "summary": item.get("summary","")[:100] if item.get("summary") else ""
            })
        return {"summary": {"outlook": conclusion}, "articles": articles}
    except:
        return {"summary": None, "articles": []}


# ---------------------------------------------------------------------------
# /stock/{ticker}
# ---------------------------------------------------------------------------

@router.get("/stock/{ticker}")
async def get_stock_info(ticker: str):
    ticker = ticker.upper()
    cached = stock_cache.get(f"info_{ticker}")
    if cached:
        return cached
    try:
        stock = yf.Ticker(ticker)
        info = stock.info
        hist_1d = stock.history(period="5d")
        if hist_1d.empty:
            raise HTTPException(status_code=404, detail="Ticker data not found")
        cur = hist_1d['Close'].iloc[-1]
        prev = hist_1d['Close'].iloc[-2] if len(hist_1d) > 1 else info.get('previousClose')
        if prev is None or pd.isna(prev):
            prev = cur
        pct = ((cur - prev) / prev) * 100 if prev != 0 else 0
        result = {
            "name": info.get("longName", ticker),
            "current_price": round(cur, 2),
            "change": round(cur - prev, 2),
            "pct_change": round(pct, 2),
            "currency": info.get("currency", "USD"),
            "market_cap": info.get("marketCap"),
            "pe_ratio": info.get("trailingPE"),
            "eps": info.get("trailingEps"),
            "dividend_yield": info.get("dividendYield"),
            "52w_high": info.get("fiftyTwoWeekHigh"),
            "52w_low": info.get("fiftyTwoWeekLow"),
            "revenue": info.get("totalRevenue")
        }
        stock_cache.set(f"info_{ticker}", result)
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ---------------------------------------------------------------------------
# /stock/{ticker}/history
# ---------------------------------------------------------------------------

@router.get("/stock/{ticker}/history")
async def get_stock_history(ticker: str):
    ticker = ticker.upper()
    cached = stock_cache.get(f"hist_{ticker}")
    if cached:
        return cached
    try:
        stock = yf.Ticker(ticker)
        hist = stock.history(period="6mo", interval="1d")
        if hist.empty:
            raise HTTPException(status_code=404, detail="No history found")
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
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ---------------------------------------------------------------------------
# /stock/{ticker}/summary
# ---------------------------------------------------------------------------

@router.get("/stock/{ticker}/summary")
async def get_company_summary(ticker: str):
    from database import SessionLocal, CompanySummary
    db = SessionLocal()
    summary = db.query(CompanySummary).filter(
        CompanySummary.ticker == ticker.upper()
    ).order_by(CompanySummary.fiscal_year.desc()).first()
    db.close()
    if not summary:
        return {"has_data": False}
    return {
        "has_data": True,
        "business_scope": summary.business_scope,
        "moat": summary.moat,
        "risks": summary.risks,
        "financial_performance": summary.financial_performance,
        "fiscal_year": summary.fiscal_year
    }


# ── Technical Indicators ─────────────────────────────────────────────────────

@router.get("/stock/technicals/{symbol}")
async def get_stock_technicals(symbol: str):
    symbol = symbol.upper()
    cached = stock_cache.get(f"tech_{symbol}")
    if cached: return cached

    try:
        hist = yf.Ticker(symbol).history(period="1y")
        if hist.empty or len(hist) < 30:
            return {"error": "Not enough data"}

        close = hist['Close']
        volume = hist['Volume']

        # RSI 14
        delta = close.diff()
        gain = delta.clip(lower=0).rolling(14).mean()
        loss = (-delta.clip(upper=0)).rolling(14).mean()
        rs = gain / loss
        rsi = round(float(100 - 100 / (1 + rs.iloc[-1])), 1)

        # MA50 / MA200
        ma50 = round(float(close.rolling(50).mean().iloc[-1]), 2)
        ma200 = round(float(close.rolling(200).mean().iloc[-1]), 2) if len(close) >= 200 else None
        price_now = round(float(close.iloc[-1]), 2)
        ma_signal = "golden_cross" if ma50 > (ma200 or ma50) else "death_cross"

        # 52W position
        high52 = float(close.max())
        low52 = float(close.min())
        pos52 = round((price_now - low52) / (high52 - low52) * 100, 1) if high52 != low52 else 50

        # Volume trend
        vol_10 = float(volume.rolling(10).mean().iloc[-1])
        vol_30 = float(volume.rolling(30).mean().iloc[-1])
        vol_trend = round((vol_10 / vol_30 - 1) * 100, 1) if vol_30 else 0

        # MACD (12, 26, 9)
        n = 60
        ema12 = close.ewm(span=12).mean()
        ema26 = close.ewm(span=26).mean()
        macd_line = ema12 - ema26
        signal_line = macd_line.ewm(span=9).mean()
        histogram = macd_line - signal_line
        macd_data = {
            "dates": [d.strftime("%Y-%m-%d") for d in macd_line.index[-n:]],
            "macd": [round(float(v), 4) for v in macd_line.iloc[-n:]],
            "signal": [round(float(v), 4) for v in signal_line.iloc[-n:]],
            "histogram": [round(float(v), 4) for v in histogram.iloc[-n:]]
        }

        # Bollinger Bands (20, 2)
        sma20 = close.rolling(20).mean()
        std20 = close.rolling(20).std()
        bb_upper = sma20 + 2 * std20
        bb_lower = sma20 - 2 * std20
        bb_pct = (close - bb_lower) / (bb_upper - bb_lower)
        bb_data = {
            "dates": [d.strftime("%Y-%m-%d") for d in close.index[-n:]],
            "price": [round(float(v), 2) for v in close.iloc[-n:]],
            "upper": [round(float(v), 2) for v in bb_upper.iloc[-n:]],
            "middle": [round(float(v), 2) for v in sma20.iloc[-n:]],
            "lower": [round(float(v), 2) for v in bb_lower.iloc[-n:]],
            "pct_b": round(float(bb_pct.iloc[-1]), 3)
        }

        result = {
            "symbol": symbol, "price": price_now,
            "rsi": rsi,
            "ma50": ma50, "ma200": ma200, "ma_signal": ma_signal,
            "pos_52w": pos52,
            "volume_trend": vol_trend,
            "macd": macd_data,
            "bollinger": bb_data
        }
        stock_cache.set(f"tech_{symbol}", result, ttl=300)
        return result
    except Exception as e:
        return {"error": str(e)}


@router.get("/stock/{ticker}/earnings-surprise")
async def get_earnings_surprise(ticker: str):
    """Earnings Surprise history: EPS actual vs estimate vs surprise% (Finnhub)"""
    try:
        cache_key = f"earnings_{ticker.upper()}"
        cached = stock_cache.get(cache_key)
        if cached:
            return cached
        if not FINNHUB_API_KEY:
            return {"error": "FINNHUB_API_KEY not set", "quarters": []}
        url = f"https://finnhub.io/api/v1/stock/earnings?symbol={ticker.upper()}&token={FINNHUB_API_KEY}"
        r = requests.get(url, timeout=10)
        data = r.json()
        if not isinstance(data, list):
            return {"error": str(data), "quarters": []}
        quarters = []
        for item in data[:8]:
            quarters.append({
                "period":   item.get("period", ""),
                "estimate": item.get("estimate"),
                "actual":   item.get("actual"),
                "surprise": item.get("surprisePercent")
            })
        result = {"ticker": ticker.upper(), "quarters": quarters}
        stock_cache.set(cache_key, result, ttl=21600)
        return result
    except Exception:
        return {"error": traceback.format_exc(), "quarters": []}


# ── Peer Comparison ─────────────────────────────────────────────────────────

import concurrent.futures

# 同業映射表
PEER_MAP = {
    "能源/核電": ["CEG", "NEE", "VST", "ETR", "D", "NRG", "AES", "DUK"],
    "半導體": ["NVDA", "AMD", "INTC", "QCOM", "AVGO", "MU", "TXN", "ARM"],
    "科技巨頭": ["AAPL", "MSFT", "GOOGL", "META", "AMZN", "TSLA", "NFLX", "ORCL"],
    "AI雲端": ["MSFT", "GOOGL", "AMZN", "META", "NVDA", "CRM", "SNOW", "PLTR"],
    "金融銀行": ["JPM", "BAC", "WFC", "GS", "MS", "C", "BLK", "AXP"],
    "生技醫療": ["JNJ", "PFE", "ABBV", "MRK", "LLY", "AMGN", "GILD", "BMY"],
    "汽車": ["TSLA", "GM", "F", "TM", "HMC", "STLA", "RIVN", "NIO"],
    "零售消費": ["AMZN", "WMT", "COST", "TGT", "HD", "LOW", "NKE", "MCD"],
    "航太國防": ["LMT", "RTX", "BA", "NOC", "GD", "L3H", "HII", "TDG"]
}

def fetch_single_peer(ticker_symbol: str, target_ticker: str):
    """抓取單一股票的同業指標"""
    try:
        t = yf.Ticker(ticker_symbol)
        info = t.info
        
        def clean_val(val, factor=1.0):
            if val is None or (isinstance(val, float) and np.isnan(val)): return None
            try: return round(float(val) * factor, 2)
            except: return None

        return {
            "ticker": ticker_symbol,
            "name": info.get("shortName", ticker_symbol),
            "is_target": ticker_symbol == target_ticker,
            "pe": clean_val(info.get("trailingPE")),
            "pb": clean_val(info.get("priceToBook")),
            "ev_ebitda": clean_val(info.get("enterpriseToEbitda")),
            "roe": clean_val(info.get("returnOnEquity"), 100),
            "rev_growth": clean_val(info.get("revenueGrowth"), 100),
            "eps_growth": clean_val(info.get("earningsGrowth"), 100),
            "market_cap": clean_val(info.get("marketCap", 0) / 1e9), 
            "sector": info.get("sector")
        }
    except:
        return {"ticker": ticker_symbol, "name": ticker_symbol, "is_target": ticker_symbol == target_ticker}

@router.get("/stock/peer-comparison/{ticker}")
async def get_peer_comparison(ticker: str):
    ticker = ticker.upper()
    cache_key = f"peer_comp_{ticker}"
    cached = stock_cache.get(cache_key)
    if cached: return cached

    group_name = None
    peer_list = []
    for g_name, tickers in PEER_MAP.items():
        if ticker in tickers:
            group_name = g_name
            peer_list = tickers
            break
    
    if not group_name:
        return {"error": "No peer group found", "peers": [], "query_ticker": ticker}

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        futures = [executor.submit(fetch_single_peer, p, ticker) for p in peer_list]
        results = [f.result() for f in futures]

    res = {"ticker": ticker, "group_name": group_name, "query_ticker": ticker, "peers": results}
    stock_cache.set(cache_key, res, ttl=3600)
    return res
