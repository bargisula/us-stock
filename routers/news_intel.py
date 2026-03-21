"""
News Intelligence — FastAPI Router
Fetches Yahoo Finance RSS headlines, runs Groq analysis,
returns structured JSON for the 開盤情報 tab.

Endpoints:
  GET /news/intel   — Headlines + AI analysis (cache 15 min; ?refresh=true to force)
"""
import datetime
import json
import feedparser
from fastapi import APIRouter, Query
from utils.cache import market_cache
from utils.ai_helpers import ask_ai

router = APIRouter(prefix="/news", tags=["news"])

CACHE_KEY = "news_intel"
CACHE_TTL = 900  # 15 minutes

RSS_SOURCES = [
    {"url": "https://finance.yahoo.com/rss/headline?s=TSLA,SPY,QQQ", "label": "股市頭條"},
    {"url": "https://finance.yahoo.com/rss/economy",                  "label": "總體經濟"},
    {"url": "https://finance.yahoo.com/rss/fed",                      "label": "聯準會動態"},
]

SYSTEM_PROMPT = (
    "你是一位專業的華爾街金融分析師。"
    "請用繁體中文回答，語氣精煉、客觀、專業。"
    "回答要具體，直指市場關鍵訊號，不流於表面。"
)


def _fetch_headlines() -> list[dict]:
    """Fetch and deduplicate headlines from all RSS sources."""
    seen, items = set(), []
    for src in RSS_SOURCES:
        try:
            feed = feedparser.parse(src["url"])
            for entry in feed.entries[:8]:
                title = entry.get("title", "").strip()
                if not title or title in seen:
                    continue
                seen.add(title)
                items.append({
                    "title":   title,
                    "summary": entry.get("description", entry.get("summary", ""))[:200].strip(),
                    "source":  src["label"],
                    "link":    entry.get("link", ""),
                })
        except Exception:
            pass
    return items


def _build_analysis(headlines: list[dict]) -> dict:
    """
    Call Groq to generate opening market analysis.
    Returns {"text": str, "sentiment": str, "confidence": str, "signal": str}.
    Falls back to plain text with regex sentiment if JSON parsing fails.
    """
    today = datetime.date.today().strftime("%Y-%m-%d")
    news_text = "\n".join(f"- {h['title']}: {h['summary']}" for h in headlines[:24])

    prompt = f"""今天是 {today}。請根據以下即時財經新聞，以 JSON 格式輸出開盤情報分析。

必須嚴格輸出有效 JSON，格式如下（不要輸出任何 JSON 以外的文字）：
{{
  "text": "（400 字以內的完整開盤情報分析，使用 **【宏觀因素】** / **【微觀焦點】** / **【市場情緒】** / **【極短期觀察】** 四個粗體標題分段）",
  "sentiment": "risk-on" 或 "risk-off" 或 "neutral",
  "confidence": "高" 或 "中" 或 "低",
  "signal": "（一句話說明情緒判斷的核心依據，15 字以內）"
}}

新聞素材：
{news_text}
"""
    raw = ask_ai(prompt, system_msg=SYSTEM_PROMPT)

    # Try to parse structured JSON
    try:
        # Strip markdown code fences if present
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("```")[1]
            if cleaned.startswith("json"):
                cleaned = cleaned[4:]
        parsed = json.loads(cleaned)
        return {
            "text":       parsed.get("text", raw),
            "sentiment":  parsed.get("sentiment", "neutral"),
            "confidence": parsed.get("confidence", "中"),
            "signal":     parsed.get("signal", ""),
        }
    except Exception:
        # Fallback: return plain text, sentiment will be detected by frontend regex
        return {"text": raw, "sentiment": None, "confidence": None, "signal": ""}


@router.get("/intel")
async def news_intel(refresh: bool = Query(False)):
    if not refresh:
        cached = market_cache.get(CACHE_KEY)
        if cached:
            return cached

    headlines = _fetch_headlines()
    try:
        parsed = _build_analysis(headlines)
    except Exception:
        parsed = {"text": "AI 分析暫時無法載入，請稍後重試。", "sentiment": None, "confidence": None, "signal": ""}

    result = {
        "updated_at":     datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "headline_count": len(headlines),
        "headlines":      headlines,
        "analysis":       parsed["text"],
        "sentiment":      parsed["sentiment"],    # "risk-on" | "risk-off" | "neutral" | null
        "confidence":     parsed["confidence"],   # "高" | "中" | "低" | null
        "signal":         parsed["signal"],       # 情緒判斷依據
    }
    market_cache.set(CACHE_KEY, result, ttl=CACHE_TTL)
    return result
