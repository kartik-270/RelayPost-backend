"""Single-call article repurposing service (1 LLM call per article, quota-capped)."""
import os
import json
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote
import uuid

from sqlalchemy.orm import Session
from sqlalchemy import func

from app.models import models
from app.services.growth.llm import call_growth_llm_json
from app.services.growth.prompts import CONSOLIDATED_REPURPOSE_PROMPT
from app.services.growth.utm import FRONTEND_URL, build_utm_url, category_slug


GROWTH_DAILY_CAP = int(os.environ.get("GROWTH_DAILY_CAP") or "3")


def _normalize_takeaways(raw) -> str:
    if not raw:
        return "None"
    items = []
    for entry in raw[:5]:
        if isinstance(entry, dict):
            text = entry.get("point") or entry.get("title") or entry.get("text") or json.dumps(entry)
            items.append(str(text))
        else:
            items.append(str(entry))
    return "; ".join(items)


def _fallback_assets(article: models.Article, utm_campaign: str) -> dict:
    """Deterministic zero-LLM fallback if Gemini key missing or rate-limited."""
    cat = article.category_name or "Intelligence"
    summary = article.ai_summary or article.excerpt or article.subtitle or article.title
    url_tg = build_utm_url(article.slug, cat, "telegram", utm_campaign)
    url_x = build_utm_url(article.slug, cat, "x", utm_campaign)
    url_bsky = build_utm_url(article.slug, cat, "bluesky", utm_campaign)
    url_li = build_utm_url(article.slug, cat, "linkedin", utm_campaign)
    url_ig = build_utm_url(article.slug, cat, "instagram", utm_campaign)
    url_quora = build_utm_url(article.slug, cat, "quora", utm_campaign)
    url_shorts = build_utm_url(article.slug, cat, "youtube_shorts", utm_campaign)
    return {
        "telegram": {
            "headline": article.title[:100],
            "bullets": [summary[:160]],
            "cta": "Read the full breakdown on RelayPost",
            "url": url_tg,
        },
        "x": {
            "thread": [
                f"{article.title[:220]} — key shift explained.",
                f"{summary[:240]} Read more: {url_x}",
            ]
        },
        "bluesky": {"post": f"{article.title[:160]} — {url_bsky}"},
        "linkedin": {"post": f"{article.title}\n\n{summary}\n\nRead full analysis: {url_li}\n\n#{cat.replace(' ', '')} #RelayPost"},
        "instagram": {
            "caption": f"{article.title}\n\n{summary[:220]}\n\nRead the full report on RelayPost (link in bio).",
            "slides": [
                {"title": article.title[:60], "body": (article.subtitle or summary)[:90]},
                {"title": "Key Takeaway", "body": summary[:120]},
                {"title": "Read Full Report", "body": "Visit RelayPost for the complete breakdown."},
            ],
            "url": url_ig,
        },
        "shorts_script": {
            "title": article.title[:70],
            "duration_seconds": 35,
            "hook_0_3s": article.title,
            "beats": [{"time": "0-35s", "visual": "Article headline + hero", "voiceover": summary[:220]}],
            "cta_url": url_shorts,
        },
        "quora": {
            "target_question_angle": f"What should we know about {article.title}?",
            "draft_answer": f"{summary}\n\nFull breakdown: {url_quora}",
        },
    }


def _slide_image_url(title: str, body: str, category: str, slide_num: int, bg_url: Optional[str] = None) -> str:
    base = FRONTEND_URL.rstrip("/")
    qs = (
        f"title={quote(title[:90])}"
        f"&body={quote(body[:160])}"
        f"&category={quote((category or 'Intelligence')[:40])}"
        f"&slide={slide_num}"
    )
    if bg_url:
        qs += f"&bg={quote(bg_url)}"
    return f"{base}/api/growth/slide?{qs}"


async def repurpose_article(
    db: Session,
    article_id: uuid.UUID,
    enforce_daily_cap: bool = True,
    force: bool = False,
) -> Optional[models.GrowthCampaign]:
    """
    Generate multi-platform growth assets for a published article using 1 consolidated LLM call.
    Skips duplicate campaigns unless `force=True`, and respects `GROWTH_DAILY_CAP`.
    """
    article = db.query(models.Article).filter(models.Article.id == article_id).first()
    if not article or article.status != models.ArticleStatus.PUBLISHED:
        return None

    existing = (
        db.query(models.GrowthCampaign)
        .filter(models.GrowthCampaign.article_id == article.id)
        .first()
    )
    if existing and not force:
        return existing

    if enforce_daily_cap and not force:
        since = datetime.now(timezone.utc) - timedelta(hours=24)
        today_count = (
            db.query(func.count(models.GrowthCampaign.id))
            .filter(models.GrowthCampaign.created_at >= since)
            .scalar()
        ) or 0
        if today_count >= GROWTH_DAILY_CAP:
            print(f"[GROWTH] Daily cap ({GROWTH_DAILY_CAP}) reached — skipping auto-repurpose for {article.slug}.")
            return None

    cat_name = article.category_name or "Intelligence"
    utm_campaign = f"art-{article.slug[:40]}"

    urls = {
        "url_telegram": build_utm_url(article.slug, cat_name, "telegram", utm_campaign),
        "url_x": build_utm_url(article.slug, cat_name, "x", utm_campaign),
        "url_bluesky": build_utm_url(article.slug, cat_name, "bluesky", utm_campaign),
        "url_linkedin": build_utm_url(article.slug, cat_name, "linkedin", utm_campaign),
        "url_instagram": build_utm_url(article.slug, cat_name, "instagram", utm_campaign),
        "url_quora": build_utm_url(article.slug, cat_name, "quora", utm_campaign),
        "url_shorts": build_utm_url(article.slug, cat_name, "youtube_shorts", utm_campaign),
    }

    prompt = CONSOLIDATED_REPURPOSE_PROMPT.format(
        title=article.title,
        subtitle=article.subtitle or "",
        category=cat_name,
        summary=article.ai_summary or article.excerpt or "",
        takeaways=_normalize_takeaways(article.key_takeaways),
        excerpt=(article.excerpt or "")[:500],
        **urls,
    )
    generated = None
    res = await call_growth_llm_json(prompt, temperature=0.65, timeout_seconds=25.0)
    if isinstance(res, dict) and any(k in res for k in ("telegram", "x", "linkedin")):
        generated = res

    if not generated:
        generated = _fallback_assets(article, utm_campaign)

    campaign = models.GrowthCampaign(
        article_id=article.id,
        title=article.title,
        category_name=cat_name,
        utm_campaign=utm_campaign,
        status="active",
    )
    db.add(campaign)
    db.flush()

    now = datetime.now(timezone.utc)
    channel_map = [
        ("telegram", generated.get("telegram"), urls["url_telegram"], article.hero_image, timedelta(minutes=15)),
        ("x", generated.get("x"), urls["url_x"], None, timedelta(minutes=45)),
        ("bluesky", generated.get("bluesky"), urls["url_bluesky"], None, timedelta(hours=1)),
        ("linkedin", generated.get("linkedin"), urls["url_linkedin"], article.hero_image, timedelta(hours=2)),
        ("instagram", generated.get("instagram"), urls["url_instagram"], article.hero_image, timedelta(hours=3)),
        ("shorts_script", generated.get("shorts_script"), urls["url_shorts"], None, None),
        ("quora", generated.get("quora"), urls["url_quora"], None, None),
    ]

    for ch, ch_payload, utm_url, media_url, offset in channel_map:
        if not ch_payload:
            continue
        payload_dict = ch_payload if isinstance(ch_payload, dict) else {"text": str(ch_payload)}
        if ch == "instagram" and isinstance(payload_dict.get("slides"), list):
            payload_dict["slide_image_urls"] = [
                _slide_image_url(
                    s.get("title", article.title),
                    s.get("body", ""),
                    cat_name,
                    idx + 1,
                    article.hero_image if idx == 0 else None,
                )
                for idx, s in enumerate(payload_dict["slides"][:5])
                if isinstance(s, dict)
            ]
        # Manual-only channels default to manual_ready upon approval; script/quora stay pending_approval for review
        asset = models.GrowthAsset(
            campaign_id=campaign.id,
            article_id=article.id,
            channel=ch,
            variant_label="A",
            payload=payload_dict,
            media_url=media_url,
            utm_url=utm_url,
            status="pending_approval",
            scheduled_at=(now + offset) if offset else None,
        )
        db.add(asset)

    # Log a single admin notification linking to /admin/marketing
    notif = models.AdminNotification(
        title="Growth Assets Ready for Review",
        message=f"Repurposed '{article.title}' into 7 channel assets.",
        type=models.NotificationType.INFO,
        link="/admin/marketing",
    )
    db.add(notif)
    db.commit()
    db.refresh(campaign)
    return campaign
