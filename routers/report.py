"""
當日快報 — FastAPI Router

Synthesises Layer 1–3 (Dalio), Crisis Radar, and Opening Intel into a
single daily briefing. Report is saved to reports/daily/YYYY-MM-DD.json
so historical readings can be audited.

Endpoints:
  GET /report/daily        — Return today's briefing (generate + save if not yet done)
  GET /report/daily/list   — List all saved report dates
  GET /report/daily/{date} — Return a specific saved report (YYYY-MM-DD)
  POST /report/daily/refresh — Force regenerate today's report
"""
import datetime
import json
import pathlib
from fastapi import APIRouter, HTTPException
from utils.cache import market_cache
from utils.ai_helpers import ask_ai

router = APIRouter(prefix="/report", tags=["report"])

CACHE_KEY = "daily_report"
CACHE_TTL = 3600  # 1 hour in-memory

_REPORTS_DIR = pathlib.Path(__file__).parent.parent / "reports" / "daily"

SYSTEM_PROMPT = (
    "你是一位宏觀策略首席分析師，負責每日盤前綜合研判。"
    "請用繁體中文，語氣精煉、客觀，直指核心風險與機會。"
    "回答要具體，不流於表面，避免空洞的修飾語。"
)


def _load_all_system_data() -> dict:
    """Pull the latest cached data from other modules (non-blocking, best-effort)."""
    result = {}

    # Dalio Layers 1–3
    try:
        from utils.cache import market_cache as mc
        dalio = mc.get("dalio_status")
        if dalio:
            result["dalio"] = dalio
    except Exception:
        pass

    # Crisis Radar
    try:
        crisis = market_cache.get("crisis_score")
        if crisis:
            result["crisis"] = crisis
    except Exception:
        pass

    # Opening Intel (news analysis)
    try:
        news = market_cache.get("news_intel")
        if news:
            result["news"] = news
    except Exception:
        pass

    return result


def _build_prompt(data: dict) -> str:
    today = datetime.date.today().strftime("%Y-%m-%d")
    lines = [f"今天是 {today}。以下是各系統最新讀數：\n"]

    dalio = data.get("dalio", {})
    if dalio:
        l1 = dalio.get("layer1", {})
        l2 = dalio.get("layer2", {})
        l3 = dalio.get("layer3", {})
        lines.append(
            f"【達利三層】\n"
            f"  Layer1 世界秩序: {l1.get('state_zh','—')} (信心 {l1.get('confidence','—')}%)\n"
            f"  Layer2 債務週期: {l2.get('state','—')} (信心 {l2.get('confidence','—')}%)\n"
            f"  Layer3 宏觀引擎: {l3.get('state','—')} (信心 {l3.get('confidence','—')}%)\n"
            f"  建議配置 Regime: {dalio.get('regime','—')}\n"
        )

    crisis = data.get("crisis", {})
    if crisis:
        lines.append(
            f"【危機雷達】\n"
            f"  綜合分: {crisis.get('composite','—')} / 100\n"
            f"  歷史相似: {crisis.get('analogy',{}).get('period','—')} {crisis.get('analogy',{}).get('period_zh','')}"
            f" 相似度 {crisis.get('analogy',{}).get('similarity_pct','—')}%\n"
            f"  近期衰退機率: {crisis.get('timeline_probs',{}).get('p3_6m','—')}% (3-6月)\n"
        )

    news = data.get("news", {})
    if news:
        analysis = news.get("analysis", "")
        sentiment = news.get("sentiment", "")
        signal = news.get("signal", "")
        lines.append(
            f"【今日開盤情報】\n"
            f"  市場情緒: {sentiment} · {signal}\n"
            f"  AI 摘要: {analysis[:300]}\n"
        )

    lines.append(
        "\n請根據以上資訊，以 JSON 格式輸出當日快報：\n"
        "{\n"
        '  "title": "（當日主題，15字以內）",\n'
        '  "macro_env": "（總體環境判斷，50字以內）",\n'
        '  "risk_alerts": ["風險1", "風險2", "風險3"],\n'
        '  "allocation": {\n'
        '    "equity": "（股票方向，高配/中性/低配 + 一句說明）",\n'
        '    "bond": "（債券方向）",\n'
        '    "commodity": "（商品/黃金）",\n'
        '    "cash": "（現金）",\n'
        '    "alternative": "（另類資產）"\n'
        '  },\n'
        '  "watch_this_week": ["觀察重點1", "觀察重點2", "觀察重點3"],\n'
        '  "confidence": "高" 或 "中" 或 "低"\n'
        "}\n"
        "只輸出 JSON，不要其他文字。"
    )
    return "\n".join(lines)


def _generate_report(data: dict) -> dict:
    prompt = _build_prompt(data)
    raw = ask_ai(prompt, system_msg=SYSTEM_PROMPT)

    try:
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("```")[1]
            if cleaned.startswith("json"):
                cleaned = cleaned[4:]
        parsed = json.loads(cleaned)
    except Exception:
        # Fallback: wrap raw text
        parsed = {
            "title": "當日快報",
            "macro_env": raw[:200],
            "risk_alerts": [],
            "allocation": {},
            "watch_this_week": [],
            "confidence": "低",
        }

    today = datetime.date.today().isoformat()
    report = {
        "date":          today,
        "generated_at":  datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "source_data":   {k: bool(v) for k, v in data.items()},
        **parsed,
    }
    return report


def _save_report(report: dict) -> pathlib.Path:
    _REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = _REPORTS_DIR / f"{report['date']}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _load_saved(date_str: str) -> dict | None:
    path = _REPORTS_DIR / f"{date_str}.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return None


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/daily")
async def get_daily_report():
    """Return today's report. Generate and save if not yet created today."""
    today = datetime.date.today().isoformat()

    # 1. In-memory cache
    cached = market_cache.get(CACHE_KEY)
    if cached and cached.get("date") == today:
        return cached

    # 2. Disk cache (already generated today)
    saved = _load_saved(today)
    if saved:
        market_cache.set(CACHE_KEY, saved, ttl=CACHE_TTL)
        return saved

    # 3. Generate fresh
    data   = _load_all_system_data()
    report = _generate_report(data)
    _save_report(report)
    market_cache.set(CACHE_KEY, report, ttl=CACHE_TTL)
    return report


@router.post("/daily/refresh")
async def refresh_daily_report():
    """Force regenerate today's report (overwrites disk + cache)."""
    data   = _load_all_system_data()
    report = _generate_report(data)
    _save_report(report)
    market_cache.set(CACHE_KEY, report, ttl=CACHE_TTL)
    return report


@router.get("/daily/list")
async def list_reports():
    """Return list of all saved report dates (most recent first)."""
    if not _REPORTS_DIR.exists():
        return {"dates": []}
    dates = sorted(
        [p.stem for p in _REPORTS_DIR.glob("*.json")],
        reverse=True,
    )
    return {"dates": dates, "count": len(dates)}


@router.get("/daily/{date}")
async def get_report_by_date(date: str):
    """Return a specific saved report by date (YYYY-MM-DD)."""
    saved = _load_saved(date)
    if not saved:
        raise HTTPException(status_code=404, detail=f"No report for {date}")
    return saved
