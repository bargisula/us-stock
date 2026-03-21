import asyncio
import datetime
import json
import re
import urllib.parse
import feedparser
import requests
import yfinance as yf
from typing import Optional
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from utils.ai_helpers import ask_ai

router = APIRouter()


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class NoteCreate(BaseModel):
    ticker: str
    title: Optional[str] = None
    content: str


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


# ---------------------------------------------------------------------------
# GET /  (serve index.html)
# ---------------------------------------------------------------------------

@router.get("/", response_class=HTMLResponse)
async def read_root():
    with open("index.html", "r", encoding="utf-8") as f:
        return f.read()


@router.get("/methodology.html", response_class=HTMLResponse)
async def read_methodology():
    with open("methodology.html", "r", encoding="utf-8") as f:
        return f.read()


# ---------------------------------------------------------------------------
# Watchlist endpoints
# ---------------------------------------------------------------------------

@router.get("/watchlist")
async def get_watchlist():
    from database import SessionLocal, Watchlist
    db = SessionLocal()
    items = db.query(Watchlist).all()
    db.close()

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


@router.post("/watchlist")
async def add_to_watchlist(data: WatchlistCreate):
    from database import SessionLocal, Watchlist
    db = SessionLocal()
    symbol = data.symbol.upper()
    try:
        t = yf.Ticker(symbol)
        info = t.info
        if not info or 'longName' not in info:
            raise HTTPException(status_code=400, detail="Symbol not found in yfinance")
        name = info.get('longName', symbol)
        new_item = Watchlist(
            symbol=symbol, name=name, group_tag=data.group_tag,
            target_price=data.target_price, stop_loss=data.stop_loss, note=data.note
        )
        db.add(new_item)
        db.commit()
        db.refresh(new_item)
        return new_item
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    finally:
        db.close()


@router.patch("/watchlist/{id}")
async def update_watchlist(id: int, data: WatchlistPatch):
    from database import SessionLocal, Watchlist
    db = SessionLocal()
    item = db.query(Watchlist).filter(Watchlist.id == id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Not found")
    if data.group_tag: item.group_tag = data.group_tag
    if data.target_price is not None: item.target_price = data.target_price
    if data.stop_loss is not None: item.stop_loss = data.stop_loss
    if data.note is not None: item.note = data.note
    db.commit()
    db.refresh(item)
    db.close()
    return item


@router.delete("/watchlist/{id}")
async def delete_watchlist(id: int):
    from database import SessionLocal, Watchlist
    db = SessionLocal()
    item = db.query(Watchlist).filter(Watchlist.id == id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Not found")
    db.delete(item)
    db.commit()
    db.close()
    return {"status": "success"}


# ---------------------------------------------------------------------------
# Notes endpoints
# ---------------------------------------------------------------------------

@router.post("/notes")
async def create_note(note: NoteCreate):
    from database import SessionLocal, Note
    db = SessionLocal()
    db_note = Note(
        ticker=note.ticker.upper(), title=note.title, content=note.content,
        created_at=datetime.datetime.utcnow()
    )
    db.add(db_note)
    db.commit()
    db.refresh(db_note)
    result = {"id": db_note.id, "ticker": db_note.ticker, "title": db_note.title,
              "content": db_note.content, "created_at": str(db_note.created_at)}
    db.close()
    return result


@router.get("/notes")
async def list_notes(ticker: Optional[str] = None):
    from database import SessionLocal, Note
    db = SessionLocal()
    query = db.query(Note)
    if ticker:
        query = query.filter(Note.ticker == ticker.upper())
    res = query.order_by(Note.created_at.desc()).all()
    db.close()
    return [
        {"id": n.id, "ticker": n.ticker, "title": n.title,
         "content": n.content, "created_at": str(n.created_at)}
        for n in res
    ]


@router.put("/notes/{note_id}")
async def update_note(note_id: int, note: NoteCreate):
    from database import SessionLocal, Note
    db = SessionLocal()
    db_note = db.query(Note).filter(Note.id == note_id).first()
    if not db_note:
        raise HTTPException(status_code=404, detail="Note not found")
    db_note.ticker = note.ticker.upper()
    db_note.title = note.title
    db_note.content = note.content
    db.commit()
    db.refresh(db_note)
    result = {"id": db_note.id, "ticker": db_note.ticker, "title": db_note.title,
              "content": db_note.content, "created_at": str(db_note.created_at)}
    db.close()
    return result


@router.delete("/notes/{note_id}")
async def delete_note(note_id: int):
    from database import SessionLocal, Note
    db = SessionLocal()
    db_note = db.query(Note).filter(Note.id == note_id).first()
    if not db_note:
        raise HTTPException(status_code=404, detail="Note not found")
    db.delete(db_note)
    db.commit()
    db.close()
    return {"status": "success"}


# ---------------------------------------------------------------------------
# Research endpoints
# ---------------------------------------------------------------------------

@router.post("/research/generate")
async def generate_research(request: Request):
    from database import SessionLocal, ResearchArticle, ArticleSource
    import os
    FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY")

    body = await request.json()
    keyword = body.get("keyword", "").strip()
    if not keyword:
        raise HTTPException(status_code=400, detail="keyword required")
    db = SessionLocal()
    try:
        sources_list = []
        encoded_kw = urllib.parse.quote(keyword)
        gn_url = f"https://news.google.com/rss/search?q={encoded_kw}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
        gn_feed = feedparser.parse(gn_url)
        for entry in gn_feed.entries[:10]:
            sources_list.append({"headline": entry.title, "url": entry.link, "source_name": "Google News", "published_at": entry.get('published', '')})
        if len(keyword) >= 2 and len(keyword) <= 5 and keyword.isalpha() and FINNHUB_API_KEY:
            today_str = datetime.date.today().strftime('%Y-%m-%d')
            from_str = (datetime.date.today() - datetime.timedelta(days=14)).strftime('%Y-%m-%d')
            fh_url = f"https://finnhub.io/api/v1/company-news?symbol={keyword.upper()}&from={from_str}&to={today_str}&token={FINNHUB_API_KEY}"
            fh_res = requests.get(fh_url, timeout=10)
            if fh_res.status_code == 200:
                for n in fh_res.json()[:10]:
                    sources_list.append({
                        "headline": n.get('headline'), "url": n.get('url'),
                        "source_name": n.get('source', 'Finnhub'),
                        "published_at": datetime.datetime.fromtimestamp(n.get('datetime', 0)).strftime('%Y-%m-%d')
                    })

        existing = db.query(ResearchArticle).filter(ResearchArticle.keyword == keyword).first()
        old_sources_dict = {}
        if existing:
            old_sources = db.query(ArticleSource).filter(ArticleSource.article_id == existing.id).all()
            for s in old_sources:
                old_sources_dict[s.url] = {"headline": s.headline, "url": s.url, "source_name": s.source_name, "published_at": s.published_at}
        for s in sources_list:
            old_sources_dict[s['url']] = s

        final_sources = sorted(old_sources_dict.values(), key=lambda x: x['published_at'], reverse=True)[:5]
        news_text = "\n".join([f"- {s['headline']}" for s in final_sources])
        prompt = f"針對主題「{keyword}」生成結構化研究簡報。新聞：\n{news_text}\n請以 JSON 格式回傳。"
        ai_response = ask_ai(prompt, "專業投資研究員")
        json_match = re.search(r'\{.*\}', ai_response, re.DOTALL)
        if not json_match:
            raise ValueError("AI 回傳格式錯誤")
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
            article = ResearchArticle(
                keyword=keyword, title=data.get("title", keyword),
                tags=json.dumps(data.get("tags", []), ensure_ascii=False),
                tickers=json.dumps(data.get("tickers", []), ensure_ascii=False),
                section_recent=data["sections"].get("recent", ""),
                section_background=data["sections"].get("background", ""),
                section_players=data["sections"].get("players", ""),
                section_risks=data["sections"].get("risks", "")
            )
            db.add(article)
            db.commit()
            db.refresh(article)

        for s in final_sources:
            db.add(ArticleSource(article_id=article.id, **s))
        db.commit()
        return {"id": article.id, "title": article.title}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.get("/research")
async def list_research(search: Optional[str] = None, tag: Optional[str] = None):
    from database import SessionLocal, ResearchArticle
    db = SessionLocal()
    query = db.query(ResearchArticle)
    if search:
        query = query.filter(ResearchArticle.title.contains(search))
    articles = query.order_by(ResearchArticle.updated_at.desc()).all()
    res = [{"id": a.id, "keyword": a.keyword, "title": a.title, "tags": json.loads(a.tags), "tickers": json.loads(a.tickers), "updated_at": a.updated_at} for a in articles]
    db.close()
    return res


@router.get("/research/{article_id}")
async def get_research_detail(article_id: int):
    from database import SessionLocal, ResearchArticle, ArticleSource
    db = SessionLocal()
    article = db.query(ResearchArticle).filter(ResearchArticle.id == article_id).first()
    if not article:
        raise HTTPException(status_code=404, detail="Not found")
    sources = db.query(ArticleSource).filter(ArticleSource.article_id == article_id).all()
    res = {
        "id": article.id, "title": article.title, "keyword": article.keyword,
        "tags": json.loads(article.tags), "tickers": json.loads(article.tickers),
        "section_recent": article.section_recent, "section_background": article.section_background,
        "section_players": article.section_players, "section_risks": article.section_risks,
        "sources": [{"headline": s.headline, "url": s.url, "source_name": s.source_name, "published_at": s.published_at} for s in sources]
    }
    db.close()
    return res


@router.delete("/research/{article_id}")
async def delete_research(article_id: int):
    from database import SessionLocal, ResearchArticle, ArticleSource
    db = SessionLocal()
    db.query(ArticleSource).filter(ArticleSource.article_id == article_id).delete()
    db.query(ResearchArticle).filter(ResearchArticle.id == article_id).delete()
    db.commit()
    db.close()
    return {"status": "success"}
