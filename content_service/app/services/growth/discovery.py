"""
Zero-cost external audience & creator discovery:
  1. Reddit public Atom/RSS feeds (old.reddit.com/r/{sub}/.rss via stdlib ElementTree; manual reply only)
  2. Hacker News Algolia API (100% free, unlimited, no key)
  3. Dev.to public API (100% free, no key — discovers writers with Twitter/GitHub/website handles)
  4. GitHub public user search (free, extracts opt-in email / Twitter handle / blog)
  5. YouTube Data API v3 (channels.list enrichment: subscriber count, @handle, public business email)
  6. Budget-capped Tavily search (<=3 queries/day) + public page contact email extraction
"""
import os
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import httpx
from sqlalchemy.orm import Session

from app.models import models
from app.services.automation.tools import TavilyTool
from app.services.growth.llm import call_growth_llm_json
from app.services.growth.prompts import BATCHED_OPPORTUNITY_DRAFT_PROMPT
from app.services.growth.utm import FRONTEND_URL, article_canonical_path


DEFAULT_SUBREDDITS = [s.strip() for s in (os.getenv("GROWTH_SUBREDDITS") or "technology,artificial,startups,science,economics").split(",") if s.strip()]
TAVILY_DAILY_BUDGET = int(os.getenv("GROWTH_TAVILY_DAILY_LIMIT") or "3")

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
IGNORED_EMAIL_DOMAINS = {"example.com", "sentry.io", "wixpress.com", "schema.org", "w3.org", "youtube.com", "reddit.com"}
IGNORED_EMAIL_PREFIXES = ("noreply@", "no-reply@", "donotreply@", "mailer-daemon@")
STOP_WORDS = {"about", "with", "that", "this", "from", "what", "will", "into", "their", "future", "shift", "global", "modern"}


def extract_public_email(text: Optional[str]) -> Optional[str]:
    """Extract first plausible publicly listed contact email from text/HTML."""
    if not text:
        return None
    for match in EMAIL_REGEX.findall(text):
        em = match.lower().strip(".,;:")
        if any(em.startswith(p) for p in IGNORED_EMAIL_PREFIXES):
            continue
        domain = em.split("@", 1)[-1]
        if domain in IGNORED_EMAIL_DOMAINS or domain.endswith((".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif")):
            continue
        return em
    return None


def _tokenize(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", (text or "").lower()) if w not in STOP_WORDS}


def _build_search_queries(articles: List[models.Article]) -> List[str]:
    """Distill concise 1-2 word search terms from recent articles for external APIs."""
    terms: list[str] = []
    for a in articles[:8]:
        if a.category_name:
            first_cat = re.split(r"[&,/]", a.category_name)[0].strip()
            if first_cat:
                terms.append(first_cat)
        if a.focus_keyword:
            kw_words = [w for w in re.findall(r"[A-Za-z0-9]+", a.focus_keyword) if len(w) > 2 and w.lower() not in STOP_WORDS]
            if kw_words:
                terms.append(" ".join(kw_words[:2]))
    for fallback in ("AI", "Technology", "Economy", "Science"):
        terms.append(fallback)
    return list(dict.fromkeys(t for t in terms if t))


def _match_best_article(title: str, articles: List[models.Article]) -> tuple[models.Article | None, float]:
    q_tokens = _tokenize(title)
    if not q_tokens or not articles:
        return None, 0.0
    best_art = None
    best_score = 0.0
    for art in articles:
        a_tokens = _tokenize(f"{art.title} {art.category_name or ''} {art.focus_keyword or ''}")
        overlap = len(q_tokens & a_tokens)
        if overlap == 0:
            continue
        score = overlap / max(3, min(len(q_tokens), 7))
        if score > best_score:
            best_score = score
            best_art = art
    return best_art, round(min(best_score, 1.0), 2)


async def _fetch_reddit_candidates(subreddits: List[str]) -> List[dict]:
    """Fetch public Atom RSS feeds from old.reddit.com using stdlib xml.etree.ElementTree."""
    items = []
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    headers = {"User-Agent": "Mozilla/5.0 (compatible; RelayPostGrowthBot/1.0; +https://relaypost.me)"}
    async with httpx.AsyncClient(timeout=10.0, headers=headers, follow_redirects=True) as client:
        for sub in subreddits[:5]:
            try:
                resp = await client.get(f"https://old.reddit.com/r/{sub}/.rss")
                if resp.status_code != 200:
                    continue
                root = ET.fromstring(resp.text)
                for entry in root.findall("atom:entry", ns)[:12]:
                    title_el = entry.find("atom:title", ns)
                    link_el = entry.find("atom:link", ns)
                    author_el = entry.find("atom:author/atom:name", ns)
                    content_el = entry.find("atom:content", ns)

                    title = (title_el.text or "").strip() if title_el is not None else ""
                    href = link_el.attrib.get("href", "") if link_el is not None else ""
                    author = (author_el.text or "").strip() if author_el is not None else ""
                    raw_html = (content_el.text or "") if content_el is not None else ""
                    snippet = re.sub(r"<[^>]+>", " ", raw_html)[:260].strip()

                    if not title or not href:
                        continue
                    items.append({
                        "opportunity_type": "thread",
                        "platform": "reddit",
                        "title_or_name": f"[r/{sub}] {title}"[:220],
                        "source_url": href,
                        "contact_or_handle": author.lstrip("/") if author else f"r/{sub}",
                        "category_name": sub,
                        "raw_context": snippet,
                    })
            except Exception as e:
                print(f"[DISCOVERY] Reddit RSS warning ({sub}): {e}")
    return items


async def _fetch_hn_candidates(queries: List[str]) -> List[dict]:
    """Free Hacker News Algolia API — zero auth required."""
    items = []
    cutoff = int((datetime.now(timezone.utc) - timedelta(days=5)).timestamp())
    async with httpx.AsyncClient(timeout=10.0) as client:
        for q in queries[:3]:
            try:
                resp = await client.get(
                    "https://hn.algolia.com/api/v1/search_by_date",
                    params={"query": q, "tags": "story", "numericFilters": f"created_at_i>{cutoff}", "hitsPerPage": 5},
                )
                if resp.status_code != 200:
                    continue
                for hit in resp.json().get("hits", []):
                    oid = hit.get("objectID")
                    if not oid or not hit.get("title"):
                        continue
                    items.append({
                        "opportunity_type": "thread",
                        "platform": "hn",
                        "title_or_name": hit["title"][:220],
                        "source_url": f"https://news.ycombinator.com/item?id={oid}",
                        "contact_or_handle": hit.get("author"),
                        "category_name": q,
                        "raw_context": hit.get("url") or "",
                    })
            except Exception as e:
                print(f"[DISCOVERY] HN fetch warning ({q}): {e}")
    return items


async def _fetch_devto_creators(queries: List[str]) -> List[dict]:
    """Free Dev.to public API returning active writers + Twitter/GitHub/website handles."""
    creators = []
    headers = {"User-Agent": "RelayPostGrowthResearch/1.0"}
    tags = []
    for q in queries:
        slug = re.sub(r"[^a-z0-9]", "", q.lower().split()[0])
        if slug and slug not in tags:
            tags.append(slug)
    tags = tags[:2] or ["ai", "technology"]

    async with httpx.AsyncClient(timeout=8.0, headers=headers) as client:
        for tag in tags:
            try:
                resp = await client.get(f"https://dev.to/api/articles?per_page=4&tag={tag}")
                if resp.status_code != 200:
                    continue
                for art in resp.json():
                    u = art.get("user") or {}
                    uname = u.get("username")
                    if not uname:
                        continue
                    tw = u.get("twitter_username")
                    gh = u.get("github_username")
                    web = u.get("website_url")
                    parts = [p for p in [f"@{tw} (X)" if tw else None, f"gh/{gh}" if gh else None, web] if p]
                    creators.append({
                        "opportunity_type": "creator",
                        "platform": "devto",
                        "title_or_name": f"{u.get('name') or uname} — {art.get('title', '')[:90]}"[:180],
                        "source_url": art.get("url") or f"https://dev.to/{uname}",
                        "contact_or_handle": " · ".join(parts)[:180] if parts else f"dev.to/{uname}",
                        "category_name": tag,
                        "raw_context": (art.get("description") or "")[:280],
                    })
            except Exception as e:
                print(f"[DISCOVERY] Dev.to warning ({tag}): {e}")
    return creators


async def _fetch_youtube_creators(queries: List[str]) -> List[dict]:
    """Free YouTube Data API v3 search + batched channels.list enrichment for public contact emails & @handles."""
    yt_key = os.getenv("YOUTUBE_API_KEY")
    if not yt_key:
        return []
    raw_channels = {}
    async with httpx.AsyncClient(timeout=10.0) as client:
        for q in queries[:2]:
            try:
                resp = await client.get(
                    "https://www.googleapis.com/youtube/v3/search",
                    params={
                        "key": yt_key,
                        "part": "snippet",
                        "type": "channel",
                        "q": f"{q} analysis news explainer",
                        "maxResults": 5,
                    },
                )
                if resp.status_code != 200:
                    continue
                for it in resp.json().get("items", []):
                    sn = it.get("snippet", {})
                    cid = sn.get("channelId") or it.get("id", {}).get("channelId")
                    if cid and cid not in raw_channels:
                        raw_channels[cid] = {"query": q, "snippet": sn}
            except Exception as e:
                print(f"[DISCOVERY] YouTube search warning ({q}): {e}")

        if not raw_channels:
            return []

        enriched = {}
        try:
            c_resp = await client.get(
                "https://www.googleapis.com/youtube/v3/channels",
                params={"key": yt_key, "part": "snippet,statistics", "id": ",".join(list(raw_channels.keys())[:20])},
            )
            if c_resp.status_code == 200:
                for ch in c_resp.json().get("items", []):
                    enriched[ch["id"]] = ch
        except Exception as e:
            print(f"[DISCOVERY] YouTube channels enrichment warning: {e}")

    creators = []
    for cid, meta in raw_channels.items():
        ch_data = enriched.get(cid, {})
        sn = ch_data.get("snippet") or meta["snippet"]
        stats = ch_data.get("statistics") or {}
        desc = sn.get("description") or ""
        custom_url = sn.get("customUrl") or ""
        subs = int(stats.get("subscriberCount") or 0)
        email = extract_public_email(desc)

        contact_parts = []
        if email:
            contact_parts.append(email)
        if custom_url:
            contact_parts.append(custom_url)
        if subs:
            contact_parts.append(f"{subs // 1000}K subs" if subs >= 1000 else f"{subs} subs")
        contact_str = " · ".join(contact_parts) if contact_parts else (sn.get("title") or "")

        creators.append({
            "opportunity_type": "creator",
            "platform": "youtube",
            "title_or_name": sn.get("title", "YouTube Creator")[:160],
            "source_url": f"https://www.youtube.com/channel/{cid}",
            "contact_or_handle": contact_str[:180],
            "category_name": meta["query"],
            "raw_context": desc[:350],
        })
    return creators


async def _fetch_github_builders(queries: List[str]) -> List[dict]:
    """Free unauthenticated GitHub public profile search for AI/tech writers & tool authors with public contact info."""
    creators = []
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "RelayPostGrowthResearch/1.0"}
    async with httpx.AsyncClient(timeout=8.0, headers=headers) as client:
        for q in queries[:1]:
            try:
                resp = await client.get(
                    "https://api.github.com/search/users",
                    params={"q": f"{q} type:user followers:>50", "per_page": 4},
                )
                if resp.status_code != 200:
                    continue
                for u in resp.json().get("items", [])[:3]:
                    login = u.get("login")
                    if not login:
                        continue
                    u_resp = await client.get(f"https://api.github.com/users/{login}")
                    if u_resp.status_code != 200:
                        continue
                    prof = u_resp.json()
                    email = extract_public_email(prof.get("email") or prof.get("bio"))
                    twitter = prof.get("twitter_username")
                    if not (email or twitter or prof.get("blog")):
                        continue
                    parts = [p for p in [email, f"@{twitter}" if twitter else None, prof.get("blog")] if p]
                    creators.append({
                        "opportunity_type": "creator",
                        "platform": "github",
                        "title_or_name": (prof.get("name") or login)[:160],
                        "source_url": prof.get("html_url") or f"https://github.com/{login}",
                        "contact_or_handle": " · ".join(parts)[:180],
                        "category_name": q,
                        "raw_context": (prof.get("bio") or "")[:300],
                    })
            except Exception as e:
                print(f"[DISCOVERY] GitHub discovery warning: {e}")
    return creators


async def _fetch_tavily_creators(queries: List[str]) -> List[dict]:
    """Optional capped Tavily search (max TAVILY_DAILY_BUDGET queries) + public contact email extraction."""
    tavily = TavilyTool()
    if not tavily.client or TAVILY_DAILY_BUDGET <= 0:
        return []
    results = []
    async with httpx.AsyncClient(timeout=4.0, follow_redirects=True) as client:
        for q in queries[:TAVILY_DAILY_BUDGET]:
            hits = await tavily.search(f"{q} independent newsletter OR substack author contact", topic="general", max_results=3)
            for h in hits:
                url = h.get("url")
                if not url:
                    continue
                snippet = h.get("content") or ""
                email = extract_public_email(snippet)
                if not email:
                    try:
                        page_resp = await client.get(url, headers={"User-Agent": "RelayPostGrowthResearch/1.0"})
                        if page_resp.status_code == 200:
                            email = extract_public_email(page_resp.text[:120000])
                    except Exception:
                        pass
                results.append({
                    "opportunity_type": "creator",
                    "platform": "web",
                    "title_or_name": (h.get("title") or url)[:180],
                    "source_url": url,
                    "contact_or_handle": email,
                    "category_name": q,
                    "raw_context": snippet[:300],
                })
    return results


async def run_daily_discovery(db: Session) -> dict:
    """Discover relevant public discussions and creators at $0 cost and draft batched replies."""
    recent_articles = (
        db.query(models.Article)
        .filter(models.Article.status == models.ArticleStatus.PUBLISHED)
        .order_by(models.Article.published_at.desc().nullslast(), models.Article.created_at.desc())
        .limit(12)
        .all()
    )
    if not recent_articles:
        return {"discovered": 0, "reason": "no_published_articles"}

    unique_topics = _build_search_queries(recent_articles)

    candidates = []
    candidates.extend(await _fetch_reddit_candidates(DEFAULT_SUBREDDITS))
    candidates.extend(await _fetch_hn_candidates(unique_topics))
    candidates.extend(await _fetch_devto_creators(unique_topics))
    candidates.extend(await _fetch_youtube_creators(unique_topics))
    candidates.extend(await _fetch_github_builders(unique_topics))
    candidates.extend(await _fetch_tavily_creators(unique_topics[:2]))

    existing_urls = {row[0] for row in db.query(models.GrowthOpportunity.source_url).all()}
    scored = []
    seen_batch = set()
    for c in candidates:
        url = c["source_url"]
        if url in existing_urls or url in seen_batch:
            continue
        seen_batch.add(url)
        matched_art, score = _match_best_article(f"{c['title_or_name']} {c.get('raw_context', '')}", recent_articles)
        if c["opportunity_type"] == "thread" and score < 0.12:
            continue
        bonus = 0.15 if extract_public_email(c.get("contact_or_handle")) else 0.0
        c["matched_article_id"] = str(matched_art.id) if matched_art else str(recent_articles[0].id)
        c["relevance_score"] = round(min(1.0, max(score, 0.35 if c["opportunity_type"] == "creator" else score) + bonus), 2)
        scored.append(c)

    scored.sort(key=lambda x: x["relevance_score"], reverse=True)
    top_candidates = scored[:10]
    if not top_candidates:
        return {"discovered": 0, "checked_candidates": len(candidates)}

    drafts_by_url = {}
    articles_ctx = [
        {
            "id": str(a.id),
            "title": a.title,
            "category": a.category_name or "Intelligence",
            "summary": (a.ai_summary or a.excerpt or "")[:200],
            "url": f"{FRONTEND_URL.rstrip('/')}{article_canonical_path(a.slug, a.category_name)}",
        }
        for a in recent_articles[:8]
    ]
    opps_ctx = [
        {
            "type": c["opportunity_type"],
            "platform": c["platform"],
            "title": c["title_or_name"],
            "contact_or_handle": c.get("contact_or_handle"),
            "source_url": c["source_url"],
            "context": c.get("raw_context", "")[:200],
        }
        for c in top_candidates
    ]
    res = await call_growth_llm_json(
        BATCHED_OPPORTUNITY_DRAFT_PROMPT.format(
            articles_context=articles_ctx,
            opportunities_json=opps_ctx,
        ),
        temperature=0.6,
        timeout_seconds=25.0,
    )
    if isinstance(res, dict) and isinstance(res.get("drafts"), list):
        for d in res["drafts"]:
            if isinstance(d, dict) and d.get("source_url"):
                drafts_by_url[d["source_url"]] = d

    inserted = 0
    for c in top_candidates:
        draft_info = drafts_by_url.get(c["source_url"], {})
        rel_art_id = draft_info.get("related_article_id") or c.get("matched_article_id")
        try:
            art_uuid = uuid.UUID(str(rel_art_id)) if rel_art_id else None
        except Exception:
            art_uuid = None

        opp = models.GrowthOpportunity(
            opportunity_type=c["opportunity_type"],
            platform=c["platform"],
            title_or_name=c["title_or_name"],
            source_url=c["source_url"],
            contact_or_handle=c.get("contact_or_handle"),
            category_name=c.get("category_name"),
            relevance_score=float(draft_info.get("relevance_score") or c["relevance_score"]),
            related_article_id=art_uuid,
            suggested_draft=draft_info.get("suggested_draft") or f"Potential {c['opportunity_type']} opportunity related to RelayPost coverage.",
            status="new",
        )
        db.add(opp)
        inserted += 1

    db.commit()
    return {"discovered": inserted, "candidates_scanned": len(candidates)}
