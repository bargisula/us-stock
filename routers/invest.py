"""
可投資標的建議 — FastAPI Router

根據宏觀主題返回對應的 ETF + 個股清單，帶即時報價。
Endpoint:
  GET /invest/ideas/{theme}   → ETFs + stocks with live price/change
"""
import os
import datetime
from typing import Optional
from fastapi import APIRouter, HTTPException
from utils.cache import market_cache

try:
    import yfinance as yf
    _YF_OK = True
except ImportError:
    _YF_OK = False

router = APIRouter(prefix="/invest", tags=["invest"])

# ── 主題 → 標的對照表 ──────────────────────────────────────────────────────
THEME_MAP = {
    "gold": {
        "name": "黃金 Gold",
        "desc": "避險資產首選，美元弱勢/衰退/地緣風險時通常走強",
        "etfs": [
            ("GLD",  "SPDR黃金ETF",        "最大黃金實物ETF，追蹤黃金現貨"),
            ("IAU",  "iShares黃金ETF",      "費用率較低的黃金實物ETF"),
            ("GDX",  "黃金礦商ETF",         "追蹤大型金礦公司，槓桿效果約1.5-2x"),
            ("GDXJ", "中小金礦ETF",         "中小型金礦公司，波動較大"),
        ],
        "stocks": [
            ("NEM",  "Newmont",         "全球最大黃金礦商，股息穩定"),
            ("AEM",  "Agnico Eagle",    "加拿大礦商，管理品質優"),
            ("GOLD", "Barrick Gold",    "全球第二大黃金礦商"),
            ("WPM",  "Wheaton Precious","流媒體模式金銀公司，低成本"),
            ("FNV",  "Franco-Nevada",   "黃金流媒體，無運營風險"),
        ],
    },
    "tech": {
        "name": "科技 Technology",
        "desc": "成長/擴張行情核心配置，利率下行時估值擴張",
        "etfs": [
            ("QQQ",  "Nasdaq 100 ETF",  "追蹤Nasdaq前100大科技/成長股"),
            ("XLK",  "SPDR科技板塊ETF", "標普500科技板塊，蘋果+微軟佔比高"),
            ("SOXX", "半導體ETF",       "費城半導體指數ETF"),
            ("ARKK", "ARK創新ETF",      "顛覆式創新，高貝塔高風險"),
        ],
        "stocks": [
            ("NVDA", "Nvidia",        "AI晶片龍頭，數據中心高速成長"),
            ("MSFT", "Microsoft",     "雲端+AI平台，基本面穩健"),
            ("AAPL", "Apple",         "消費科技+服務生態，高現金流"),
            ("AVGO", "Broadcom",      "半導體+網路基礎設施，高股息"),
            ("AMD",  "AMD",           "CPU/GPU雙線競爭者"),
        ],
    },
    "semiconductor": {
        "name": "半導體 Semiconductors",
        "desc": "AI基礎設施核心，供需週期明顯",
        "etfs": [
            ("SOXX", "iShares半導體ETF", "費城半導體指數，龍頭加權"),
            ("SMH",  "VanEck半導體ETF",  "以台積電/NVDA/ASML為主"),
            ("XSD",  "SPDR半導體ETF",    "等權重，中小型半導體較多"),
        ],
        "stocks": [
            ("NVDA", "Nvidia",       "AI GPU絕對龍頭"),
            ("AVGO", "Broadcom",     "ASIC/網路晶片+VMware"),
            ("AMD",  "AMD",          "CPU/GPU二號位"),
            ("TSM",  "台積電ADR",    "全球晶圓代工龍頭"),
            ("QCOM", "Qualcomm",     "行動通訊晶片龍頭"),
            ("INTC", "Intel",        "傳統CPU，轉型中"),
        ],
    },
    "defensive": {
        "name": "防禦 Defensive",
        "desc": "衰退/高波動環境首選，現金流穩定、股息吸引",
        "etfs": [
            ("XLV",  "醫療保健ETF",   "醫療設備/保險/藥廠，防禦性強"),
            ("XLP",  "必需消費ETF",   "食品/飲料/日用品，需求剛性"),
            ("XLU",  "公用事業ETF",   "電力/天然氣，高股息低波動"),
            ("VPU",  "Vanguard公用ETF","費用率更低的公用事業ETF"),
        ],
        "stocks": [
            ("UNH",  "聯合健康",   "美國最大醫療保險+Optum服務"),
            ("JNJ",  "嬌生",       "醫療設備+製藥，AAA信用評級"),
            ("PG",   "寶僑",       "日用消費品龍頭，股息王"),
            ("KO",   "可口可樂",   "全球飲料龍頭，巴菲特重倉"),
            ("NEE",  "NextEra",    "最大可再生能源公用事業"),
        ],
    },
    "healthcare": {
        "name": "醫療 Healthcare",
        "desc": "防禦核心配置，人口老化長期需求，生技具成長性",
        "etfs": [
            ("XLV",  "SPDR醫療ETF",   "大型醫療股，保險+設備+藥廠"),
            ("IBB",  "Nasdaq生技ETF",  "大型生技公司為主"),
            ("XBI",  "SPDR生技ETF",    "等權重，中小型生技較多"),
        ],
        "stocks": [
            ("UNH", "聯合健康",  "醫療保險+PBM龍頭"),
            ("LLY", "禮來",      "GLP-1減肥藥席捲市場"),
            ("JNJ", "嬌生",      "多元化醫療集團"),
            ("ABT", "雅培",      "醫療設備+快速檢測"),
            ("MRK", "默克",      "Keytruda免疫療法龍頭"),
        ],
    },
    "bond": {
        "name": "債券 Bonds",
        "desc": "衰退預期/降息週期受益，信用債需注意利差風險",
        "etfs": [
            ("TLT",  "20年期美債ETF",  "對利率最敏感，降息環境大漲"),
            ("IEF",  "7-10年美債ETF",  "中期美債，波動適中"),
            ("AGG",  "綜合債券ETF",    "美國投資級債全覆蓋"),
            ("LQD",  "投資級公司債",   "大型企業投資級債"),
            ("HYG",  "高收益債ETF",    "垃圾債，與股市相關性高"),
            ("BND",  "Vanguard全債ETF","廣泛債市覆蓋，低費用"),
        ],
        "stocks": [],
    },
    "cash": {
        "name": "現金替代 Cash Equiv.",
        "desc": "利率高峰期持有現金替代品，避險同時保有流動性",
        "etfs": [
            ("SHV",  "短期美債ETF (<1Y)", "極短期美債，幾乎無利率風險"),
            ("BIL",  "1-3月美債ETF",      "T-Bill ETF，最接近無風險利率"),
            ("SGOV", "0-3月美債ETF",      "iShares超短期，低波動"),
            ("TBIL", "3月美債ETF",        "US Treasury 3-Month bill"),
        ],
        "stocks": [],
    },
    "energy": {
        "name": "能源 Energy",
        "desc": "通膨/地緣風險受益，油價週期性明顯",
        "etfs": [
            ("XLE",  "SPDR能源ETF",   "Exxon+Chevron佔比近40%"),
            ("OIH",  "油服ETF",       "油田服務公司，上游週期放大"),
            ("VDE",  "Vanguard能源",  "廣泛能源覆蓋，費用低"),
        ],
        "stocks": [
            ("XOM",  "艾克森美孚",  "全球最大石油公司，高股息"),
            ("CVX",  "雪佛龍",      "綜合能源，自由現金流強"),
            ("SLB",  "斯倫貝謝",    "全球最大油服公司"),
            ("COP",  "康菲石油",    "上游E&P，低成本資產"),
            ("EOG",  "EOG資源",     "美國頁岩油高效生產商"),
        ],
    },
    "commodity": {
        "name": "商品 Commodities",
        "desc": "通膨保護、美元弱勢受益，需求週期敏感",
        "etfs": [
            ("GSG",  "iShares商品ETF",  "廣泛商品指數，能源為主"),
            ("PDBC", "Invesco商品ETF",  "最活躍商品ETF，費用合理"),
            ("GLD",  "黃金ETF",         "商品中避險屬性最強"),
            ("SLV",  "白銀ETF",         "工業+貴金屬雙屬性"),
            ("USO",  "原油ETF",         "WTI原油期貨滾動，注意期限結構"),
        ],
        "stocks": [
            ("FCX",  "自由港McMoRan",  "銅礦龍頭，銅價敏感"),
            ("NEM",  "Newmont",        "金礦龍頭"),
            ("BHP",  "必和必拓",       "多元礦業巨頭"),
            ("AA",   "鋁業Alcoa",      "鋁業龍頭"),
        ],
    },
    "equity": {
        "name": "美股大盤 US Equity",
        "desc": "成長行情核心配置，追蹤美國整體市場",
        "etfs": [
            ("SPY",  "S&P 500 ETF",     "標普500，美股基礎配置"),
            ("VOO",  "Vanguard S&P500", "費用最低的標普500ETF"),
            ("VTI",  "全市場ETF",       "涵蓋大中小型股，最廣泛"),
            ("IWM",  "羅素2000小型",    "小型股，景氣擴張期表現佳"),
            ("QQQ",  "Nasdaq 100",      "科技成長偏重"),
        ],
        "stocks": [
            ("AAPL", "Apple",     "最大市值，消費科技"),
            ("MSFT", "Microsoft", "雲端+AI"),
            ("AMZN", "Amazon",    "電商+AWS雲端"),
            ("NVDA", "Nvidia",    "AI晶片"),
            ("META", "Meta",      "社群媒體+AR/VR"),
        ],
    },
    "em": {
        "name": "新興市場 EM",
        "desc": "美元弱勢/全球成長加速時受益，估值通常較低",
        "etfs": [
            ("EEM",  "iShares新興市場",  "最大新興市場ETF"),
            ("VWO",  "Vanguard新興市場", "費用較低，中國佔比高"),
            ("EWT",  "台灣ETF",          "台灣股市，半導體比重高"),
            ("MCHI", "中國ETF",          "中國A+H股，政策風險高"),
            ("EWZ",  "巴西ETF",          "商品出口受益，波動大"),
        ],
        "stocks": [
            ("TSM",  "台積電ADR",    "全球晶圓代工龍頭"),
            ("PDD",  "拼多多",       "中國電商高速成長"),
            ("BABA", "阿里巴巴",     "中國電商+雲端，估值低"),
            ("VALE", "淡水河谷",     "巴西礦業龍頭，鐵礦石+鎳"),
        ],
    },
    "finance": {
        "name": "金融 Financials",
        "desc": "利率高位/陡峭化時淨息差擴大，景氣擴張期受益",
        "etfs": [
            ("XLF",  "SPDR金融ETF",   "大型金融股為主"),
            ("KBE",  "銀行股ETF",     "等權重銀行股"),
            ("KRE",  "地區銀行ETF",   "中小銀行，利率敏感"),
        ],
        "stocks": [
            ("JPM",   "摩根大通",   "全球最大銀行，護城河深"),
            ("BAC",   "美國銀行",   "最大零售銀行，利率敏感"),
            ("GS",    "高盛",       "投行+資產管理龍頭"),
            ("MS",    "摩根士丹利", "財富管理轉型成功"),
            ("BRK-B", "波克夏",     "多元金融+保險，巴菲特操盤"),
        ],
    },
    "alternative": {
        "name": "另類資產 Alternatives",
        "desc": "低相關性資產，分散組合風險",
        "etfs": [
            ("VNQ",  "不動產REITs ETF", "美國REITs廣泛覆蓋"),
            ("PDBC", "商品期貨ETF",     "多元商品，通膨保護"),
            ("GLD",  "黃金ETF",         "避險+通膨保護"),
            ("BTC-USD", "比特幣現貨",   "高波動替代資產"),
        ],
        "stocks": [
            ("PLD",  "Prologis",    "工業物流REITs龍頭"),
            ("AMT",  "美國鐵塔",    "電信基礎設施REITs"),
            ("NEM",  "Newmont",     "黃金礦商"),
        ],
    },
}

# ── 名稱模糊匹配 (L5 top_picks 的 asset name → theme key) ────────────────
_NAME_ALIAS = {
    "黃金": "gold", "gold": "gold",
    "科技": "tech", "tech": "tech", "technology": "tech",
    "半導體": "semiconductor", "semiconductors": "semiconductor",
    "防禦": "defensive", "defensive": "defensive",
    "醫療": "healthcare", "healthcare": "healthcare",
    "債券": "bond", "bonds": "bond", "bond": "bond",
    "現金": "cash", "cash": "cash",
    "能源": "energy", "energy": "energy",
    "商品": "commodity", "commodities": "commodity",
    "大盤": "equity", "美股": "equity", "equity": "equity",
    "新興": "em", "新興市場": "em", "em": "em",
    "金融": "finance", "financials": "finance",
    "另類": "alternative", "alternatives": "alternative",
}


def resolve_theme(name: str) -> Optional[str]:
    """Map an asset name (from L5) to a theme key."""
    n = name.lower().strip()
    for alias, key in _NAME_ALIAS.items():
        if alias in n:
            return key
    return None


# ── 批次抓即時報價 ─────────────────────────────────────────────────────────

def _fetch_prices(tickers: list[str]) -> dict:
    """Return {ticker: {price, change_1d}} for each ticker."""
    if not _YF_OK or not tickers:
        return {}
    result = {}
    try:
        import yfinance as yf
        # Use Tickers for batch info — more reliable than download for pricing
        batch = yf.Tickers(" ".join(tickers))
        for t in tickers:
            try:
                hist = batch.tickers[t].history(period="5d", auto_adjust=True)
                if len(hist) >= 2:
                    p  = float(hist["Close"].iloc[-1])
                    p0 = float(hist["Close"].iloc[-2])
                    result[t] = {
                        "price":     round(p, 2),
                        "change_1d": round((p - p0) / p0 * 100, 2),
                    }
                elif len(hist) == 1:
                    result[t] = {
                        "price":     round(float(hist["Close"].iloc[-1]), 2),
                        "change_1d": None,
                    }
            except Exception:
                pass
    except Exception:
        pass
    return result


# ── Endpoint ───────────────────────────────────────────────────────────────

@router.get("/ideas/{theme}")
async def get_invest_ideas(theme: str, refresh: bool = False):
    """
    Return ETF + stock list for a macro theme with live prices.
    Cached 15 min.
    """
    theme = theme.lower().strip()
    if theme not in THEME_MAP:
        # Try alias resolution
        resolved = resolve_theme(theme)
        if resolved:
            theme = resolved
        else:
            raise HTTPException(status_code=404, detail=f"Unknown theme: {theme}. Valid: {list(THEME_MAP)}")

    cache_key = f"invest_ideas_{theme}"
    if not refresh:
        cached = market_cache.get(cache_key)
        if cached:
            return cached

    info = THEME_MAP[theme]
    etf_tickers   = [t for t, _, _ in info["etfs"]]
    stock_tickers = [t for t, _, _ in info["stocks"]]
    all_tickers   = etf_tickers + stock_tickers

    prices = _fetch_prices(all_tickers)

    def _build(items, ticker_list):
        out = []
        for ticker, name, desc in items:
            p = prices.get(ticker, {})
            out.append({
                "ticker":    ticker,
                "name":      name,
                "desc":      desc,
                "price":     p.get("price"),
                "change_1d": p.get("change_1d"),
            })
        return out

    result = {
        "theme":      theme,
        "name":       info["name"],
        "desc":       info["desc"],
        "etfs":       _build(info["etfs"],   etf_tickers),
        "stocks":     _build(info["stocks"], stock_tickers),
        "fetched_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    market_cache.set(cache_key, result, ttl=900)   # 15 min
    return result


@router.get("/themes")
async def list_themes():
    """List all available themes."""
    return [{"key": k, "name": v["name"], "desc": v["desc"]}
            for k, v in THEME_MAP.items()]
