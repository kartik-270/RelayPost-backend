"""Growth & Distribution API router (attribution proxy, approval inbox, discovery, audience mail)."""
import asyncio
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.auth_deps import get_current_admin, get_current_publisher, TokenData
from app.core.database import SessionLocal, get_db
from app.models import models
from app.services.growth.advisor import fetch_tracking_summary, get_cached_insights, run_weekly_advisor
from app.services.growth.discovery import extract_public_email, run_daily_discovery
from app.services.growth.publishers import dispatch_single_asset, get_channel_readiness
from app.services.growth.repurposer import repurpose_article
from app.services.growth.utm import FRONTEND_URL, build_utm_url, sign_opt_out_token

router = APIRouter(tags=["Growth & Distribution"])

AUTH_SERVICE_URL = os.environ.get("AUTH_SERVICE_URL") or "http://auth_service:8000"
TRACKING_SERVICE_URL = os.environ.get("TRACKING_SERVICE_URL") or "http://tracking_service:8003"
INTERNAL_SECRET = os.environ.get("INTERNAL_SECRET") or "relaypost-internal"
GROWTH_EMAIL_BATCH_MAX = int(os.environ.get("GROWTH_EMAIL_BATCH_MAX") or "200")


# ── Public Attribution Proxy ──────────────────────────────────────────────────

class TrackEventPayload(BaseModel):
    anon_session_id: str
    user_id: Optional[str] = None
    event_type: str
    content_type: Optional[str] = None
    content_id: Optional[str] = None
    slug: Optional[str] = None
    category: Optional[str] = None
    utm_source: Optional[str] = None
    utm_medium: Optional[str] = None
    utm_campaign: Optional[str] = None
    utm_content: Optional[str] = None
    referrer_domain: Optional[str] = None
    duration_seconds: int = 0
    is_returning: bool = False


@router.post("/public/track")
async def proxy_track_event(payload: TrackEventPayload):
    """Fail-open proxy forwarding first-party attribution events to internal tracking_service."""
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            await client.post(f"{TRACKING_SERVICE_URL}/events", json=payload.model_dump())
    except Exception:
        pass
    return {"ok": True}


# ── Admin Overview & Analytics ────────────────────────────────────────────────

@router.get("/admin/growth/overview")
async def get_growth_overview(
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_publisher),
):
    asset_counts = dict(
        db.query(models.GrowthAsset.status, func.count(models.GrowthAsset.id))
        .group_by(models.GrowthAsset.status)
        .all()
    )
    opp_counts = dict(
        db.query(models.GrowthOpportunity.status, func.count(models.GrowthOpportunity.id))
        .group_by(models.GrowthOpportunity.status)
        .all()
    )
    campaign_count = db.query(func.count(models.GrowthCampaign.id)).scalar() or 0
    subscriber_count = (
        db.query(func.count(models.NewsletterSubscription.id))
        .filter(models.NewsletterSubscription.is_active == True)
        .scalar()
        or 0
    )

    return {
        "campaigns": int(campaign_count),
        "newsletter_leads": int(subscriber_count),
        "assets_by_status": {k: int(v) for k, v in asset_counts.items()},
        "opportunities_by_status": {k: int(v) for k, v in opp_counts.items()},
        "channels": get_channel_readiness(),
        "insights": get_cached_insights(db),
    }


@router.get("/admin/growth/analytics")
async def get_growth_analytics(
    days: int = Query(30, ge=1, le=180),
    current_user: TokenData = Depends(get_current_publisher),
):
    return await fetch_tracking_summary(days=days)


@router.post("/admin/growth/advisor/run")
async def trigger_growth_advisor(
    days: int = Query(30, ge=1, le=180),
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_admin),
):
    insight = await run_weekly_advisor(db, days=days)
    return {"status": "ok", "insights": insight}


# ── Repurposing & Approval Inbox ──────────────────────────────────────────────

@router.post("/admin/growth/repurpose/{article_id}")
async def trigger_article_repurpose(
    article_id: uuid.UUID,
    force: bool = False,
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_publisher),
):
    campaign = await repurpose_article(db, article_id, enforce_daily_cap=False, force=force)
    if not campaign:
        raise HTTPException(status_code=404, detail="Published article not found or cannot be repurposed")
    return {"campaign_id": str(campaign.id), "title": campaign.title, "assets_count": len(campaign.assets)}


@router.get("/admin/growth/assets")
def list_growth_assets(
    status: Optional[str] = None,
    channel: Optional[str] = None,
    limit: int = Query(60, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_publisher),
):
    q = db.query(models.GrowthAsset, models.GrowthCampaign).join(
        models.GrowthCampaign, models.GrowthAsset.campaign_id == models.GrowthCampaign.id
    )
    if status and status != "all":
        q = q.filter(models.GrowthAsset.status == status)
    if channel and channel != "all":
        q = q.filter(models.GrowthAsset.channel == channel)

    rows = q.order_by(models.GrowthAsset.created_at.desc()).limit(limit).all()
    return [
        {
            "id": str(asset.id),
            "campaign_id": str(asset.campaign_id),
            "article_id": str(asset.article_id) if asset.article_id else None,
            "campaign_title": camp.title,
            "category_name": camp.category_name,
            "utm_campaign": camp.utm_campaign,
            "channel": asset.channel,
            "variant_label": asset.variant_label,
            "payload": asset.payload,
            "media_url": asset.media_url,
            "utm_url": asset.utm_url,
            "status": asset.status,
            "scheduled_at": asset.scheduled_at.isoformat() if asset.scheduled_at else None,
            "published_at": asset.published_at.isoformat() if asset.published_at else None,
            "external_post_id": asset.external_post_id,
            "retry_count": asset.retry_count,
            "error_message": asset.error_message,
            "created_at": asset.created_at.isoformat() if asset.created_at else None,
        }
        for asset, camp in rows
    ]


class AssetUpdatePayload(BaseModel):
    status: Optional[str] = None
    payload: Optional[Dict[str, Any]] = None
    scheduled_at: Optional[datetime] = None
    media_url: Optional[str] = None


@router.patch("/admin/growth/assets/{asset_id}")
def update_growth_asset(
    asset_id: uuid.UUID,
    data: AssetUpdatePayload,
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_publisher),
):
    asset = db.query(models.GrowthAsset).filter(models.GrowthAsset.id == asset_id).first()
    if not asset:
        raise HTTPException(status_code=404, detail="Growth asset not found")

    allowed_statuses = {"pending_approval", "approved", "scheduled", "published", "manual_ready", "rejected"}
    if data.status is not None:
        if data.status not in allowed_statuses:
            raise HTTPException(status_code=400, detail="Invalid asset status")
        asset.status = data.status
    if data.payload is not None:
        asset.payload = data.payload
    if data.scheduled_at is not None:
        asset.scheduled_at = data.scheduled_at
    if data.media_url is not None:
        asset.media_url = data.media_url

    db.commit()
    db.refresh(asset)
    return {"id": str(asset.id), "status": asset.status}


@router.post("/admin/growth/assets/{asset_id}/publish")
async def publish_growth_asset_now(
    asset_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_admin),
):
    asset = db.query(models.GrowthAsset).filter(models.GrowthAsset.id == asset_id).first()
    if not asset:
        raise HTTPException(status_code=404, detail="Growth asset not found")
    return await dispatch_single_asset(db, asset, ignore_pacing=True)


# ── Opportunities & Creator Discovery ─────────────────────────────────────────

@router.get("/admin/growth/opportunities")
def list_growth_opportunities(
    opportunity_type: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_publisher),
):
    q = db.query(models.GrowthOpportunity)
    if opportunity_type and opportunity_type != "all":
        q = q.filter(models.GrowthOpportunity.opportunity_type == opportunity_type)
    if status and status != "all":
        q = q.filter(models.GrowthOpportunity.status == status)
    rows = q.order_by(models.GrowthOpportunity.relevance_score.desc(), models.GrowthOpportunity.created_at.desc()).limit(limit).all()
    return [
        {
            "id": str(o.id),
            "opportunity_type": o.opportunity_type,
            "platform": o.platform,
            "title_or_name": o.title_or_name,
            "source_url": o.source_url,
            "contact_or_handle": o.contact_or_handle,
            "extracted_email": extract_public_email(o.contact_or_handle),
            "category_name": o.category_name,
            "relevance_score": o.relevance_score,
            "related_article_id": str(o.related_article_id) if o.related_article_id else None,
            "suggested_draft": o.suggested_draft,
            "status": o.status,
            "created_at": o.created_at.isoformat() if o.created_at else None,
        }
        for o in rows
    ]


class OutreachSendPayload(BaseModel):
    recipient_email: Optional[str] = None
    subject: str = "Editorial collaboration with RelayPost"
    body_text: str


@router.post("/admin/growth/opportunities/{opp_id}/send-outreach")
async def send_opportunity_outreach(
    opp_id: uuid.UUID,
    payload: OutreachSendPayload,
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_admin),
):
    """
    Send a human-approved 1-to-1 collaboration email to an externally discovered creator/author.
    Strictly capped per 24h (GROWTH_OUTREACH_DAILY_CAP, default 10) to avoid spam behavior.
    """
    opp = db.query(models.GrowthOpportunity).filter(models.GrowthOpportunity.id == opp_id).first()
    if not opp:
        raise HTTPException(status_code=404, detail="Opportunity not found")

    target_email = extract_public_email(payload.recipient_email) or extract_public_email(opp.contact_or_handle)
    if not target_email:
        raise HTTPException(status_code=400, detail="No valid public contact email provided or discovered for this contact.")

    daily_cap = int(os.environ.get("GROWTH_OUTREACH_DAILY_CAP") or "10")
    state_row = db.query(models.AutomationState).filter(models.AutomationState.key == "growth_outreach_daily").first()
    today_key = datetime.now(timezone.utc).date().isoformat()
    state_val = state_row.value if state_row and isinstance(state_row.value, dict) else {}
    sent_today = int(state_val.get("count", 0)) if state_val.get("date") == today_key else 0
    if sent_today >= daily_cap:
        raise HTTPException(status_code=429, detail=f"Daily 1-to-1 outreach safety cap ({daily_cap}/day) reached.")

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            f"{AUTH_SERVICE_URL}/internal/send-outreach-email",
            headers={"X-Internal-Secret": INTERNAL_SECRET},
            json={
                "recipient_email": target_email,
                "subject": payload.subject,
                "body_text": payload.body_text,
            },
        )
        if resp.status_code != 200 or resp.json().get("status") != "sent":
            raise HTTPException(status_code=502, detail="Failed to send email via SMTP service.")

    opp.status = "engaged"
    opp.suggested_draft = payload.body_text
    if payload.recipient_email and target_email not in (opp.contact_or_handle or ""):
        opp.contact_or_handle = f"{target_email} · {opp.contact_or_handle}" if opp.contact_or_handle else target_email

    new_state = {"date": today_key, "count": sent_today + 1}
    if not state_row:
        db.add(models.AutomationState(key="growth_outreach_daily", value=new_state))
    else:
        state_row.value = new_state
    db.commit()
    return {"status": "sent", "recipient_email": target_email, "sent_today": sent_today + 1}


@router.post("/admin/growth/discovery/run")
async def trigger_growth_discovery(
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_admin),
):
    return await run_daily_discovery(db)


class OpportunityUpdatePayload(BaseModel):
    status: Optional[str] = None
    suggested_draft: Optional[str] = None
    contact_or_handle: Optional[str] = None


@router.patch("/admin/growth/opportunities/{opp_id}")
def update_growth_opportunity(
    opp_id: uuid.UUID,
    data: OpportunityUpdatePayload,
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_publisher),
):
    opp = db.query(models.GrowthOpportunity).filter(models.GrowthOpportunity.id == opp_id).first()
    if not opp:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    if data.status is not None:
        if data.status not in {"new", "approved", "engaged", "dismissed"}:
            raise HTTPException(status_code=400, detail="Invalid status")
        opp.status = data.status
    if data.suggested_draft is not None:
        opp.suggested_draft = data.suggested_draft
    if data.contact_or_handle is not None:
        opp.contact_or_handle = data.contact_or_handle
    db.commit()
    return {"id": str(opp.id), "status": opp.status}


# ── Audience Email Gathering & Lifecycle Outreach ─────────────────────────────

async def _collect_merged_audience(db: Session) -> dict:
    """Combine registered users from auth_service + quick email leads from newsletter_subscriptions."""
    auth_users = []
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{AUTH_SERVICE_URL}/internal/users/audience-emails",
                headers={"X-Internal-Secret": INTERNAL_SECRET},
            )
            if resp.status_code == 200:
                auth_users = resp.json()
    except Exception as e:
        print(f"[GROWTH AUDIENCE] Failed fetching auth users: {e}")

    opted_out_ids = {str(r.user_id) for r in db.query(models.DigestOptOut.user_id).all()}
    opted_out_emails = {r.email.lower() for r in db.query(models.DigestOptOut.email).all() if r.email}

    contacts = []
    seen_emails = set()

    for u in auth_users:
        email = (u.get("email") or "").strip().lower()
        if not email:
            continue
        seen_emails.add(email)
        is_opted_out = (u.get("user_id") in opted_out_ids) or (email in opted_out_emails)
        contacts.append({
            "user_id": u.get("user_id"),
            "email": email,
            "display_name": u.get("display_name") or email.split("@")[0],
            "tier": u.get("tier", "free"),
            "subscription_status": u.get("subscription_status", "active"),
            "country": u.get("country"),
            "source": "app_signup",
            "utm_source": None,
            "opted_out": is_opted_out,
            "created_at": u.get("created_at"),
        })

    leads = db.query(models.NewsletterSubscription).order_by(models.NewsletterSubscription.created_at.desc()).all()
    for lead in leads:
        email = (lead.email or "").strip().lower()
        if not email or email in seen_emails:
            continue
        seen_emails.add(email)
        is_opted_out = (not lead.is_active) or (email in opted_out_emails)
        contacts.append({
            "user_id": None,
            "email": email,
            "display_name": email.split("@")[0],
            "tier": "lead",
            "subscription_status": "lead",
            "country": None,
            "source": "email_capture",
            "utm_source": lead.utm_source,
            "opted_out": is_opted_out,
            "created_at": lead.created_at.isoformat() if lead.created_at else None,
        })

    active = [c for c in contacts if not c["opted_out"]]
    return {
        "total": len(contacts),
        "active_recipients": len(active),
        "opted_out_count": len(contacts) - len(active),
        "free_count": sum(1 for c in active if c["tier"] == "free"),
        "plus_pro_count": sum(1 for c in active if c["tier"] in ("plus", "pro")),
        "lead_only_count": sum(1 for c in active if c["source"] == "email_capture"),
        "contacts": contacts,
    }


@router.get("/admin/growth/audience")
async def get_growth_audience(
    tier: Optional[str] = None,
    include_opted_out: bool = False,
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_admin),
):
    merged = await _collect_merged_audience(db)
    contacts = merged["contacts"]
    if not include_opted_out:
        contacts = [c for c in contacts if not c["opted_out"]]
    if tier and tier != "all":
        contacts = [c for c in contacts if c["tier"] == tier]
    merged["contacts"] = contacts
    return merged


class EmailCampaignSendRequest(BaseModel):
    campaign_type: str = "articles"  # articles | subscription_upgrade | custom
    subject: str
    headline: str
    intro_text: str
    cta_label: str = "Explore RelayPost"
    cta_path: str = "/pricing"
    target_segment: str = "all_active"  # all_active | free_tier | leads_only
    article_ids: List[uuid.UUID] = []
    dry_run: bool = False


async def _dispatch_email_campaign_bg(recipients: List[dict], payload: EmailCampaignSendRequest, articles_payload: List[dict]):
    base_url = FRONTEND_URL.rstrip("/")
    utm_camp = f"email-{payload.campaign_type}"
    cta_url = f"{base_url}{payload.cta_path if payload.cta_path.startswith('/') else '/' + payload.cta_path}"
    sep = "&" if "?" in cta_url else "?"
    cta_url_utm = f"{cta_url}{sep}utm_source=email&utm_medium=lifecycle&utm_campaign={utm_camp}"

    sent = 0
    async with httpx.AsyncClient(timeout=20.0) as client:
        for i in range(0, len(recipients), 25):
            batch = recipients[i : i + 25]
            tasks = []
            for r in batch:
                if r.get("user_id"):
                    tok = sign_opt_out_token(r["user_id"])
                    opt_out_url = f"{base_url}/digest/opt-out?user_id={quote(r['user_id'])}&token={tok}"
                else:
                    tok = sign_opt_out_token(r["email"])
                    opt_out_url = f"{base_url}/digest/opt-out?email={quote(r['email'])}&token={tok}"

                tasks.append(
                    client.post(
                        f"{AUTH_SERVICE_URL}/internal/send-campaign-email",
                        headers={"X-Internal-Secret": INTERNAL_SECRET},
                        json={
                            "email": r["email"],
                            "display_name": r["display_name"],
                            "subject": payload.subject,
                            "headline": payload.headline,
                            "intro_text": payload.intro_text,
                            "articles": articles_payload,
                            "cta_label": payload.cta_label,
                            "cta_url": cta_url_utm,
                            "opt_out_url": opt_out_url,
                            "frontend_url": base_url,
                        },
                    )
                )
            responses = await asyncio.gather(*tasks, return_exceptions=True)
            for resp in responses:
                if not isinstance(resp, Exception) and getattr(resp, "status_code", 0) == 200 and resp.json().get("status") == "sent":
                    sent += 1
            if i + 25 < len(recipients):
                await asyncio.sleep(1.5)

    bg_db = SessionLocal()
    try:
        bg_db.add(
            models.AdminNotification(
                title="Growth Email Broadcast Sent",
                message=f"Campaign '{payload.subject}' delivered to {sent}/{len(recipients)} recipients.",
                type=models.NotificationType.SUCCESS,
                link="/admin/marketing",
            )
        )
        bg_db.commit()
    finally:
        bg_db.close()


@router.post("/admin/growth/email-campaign/send")
async def send_growth_email_campaign(
    payload: EmailCampaignSendRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: TokenData = Depends(get_current_admin),
):
    merged = await _collect_merged_audience(db)
    active = [c for c in merged["contacts"] if not c["opted_out"]]

    if payload.target_segment == "free_tier":
        recipients = [c for c in active if c["tier"] in ("free", "lead")]
    elif payload.target_segment == "leads_only":
        recipients = [c for c in active if c["source"] == "email_capture"]
    else:
        recipients = active

    recipients = recipients[:GROWTH_EMAIL_BATCH_MAX]

    # Resolve featured articles for email body
    if payload.article_ids:
        articles = db.query(models.Article).filter(
            models.Article.id.in_(payload.article_ids[:5]),
            models.Article.status == models.ArticleStatus.PUBLISHED,
        ).all()
    elif payload.campaign_type == "articles":
        articles = db.query(models.Article).filter(
            models.Article.status == models.ArticleStatus.PUBLISHED
        ).order_by(models.Article.published_at.desc().nullslast()).limit(4).all()
    else:
        articles = []

    utm_camp = f"email-{payload.campaign_type}"
    articles_payload = [
        {
            "title": a.title,
            "category": a.category_name or "Intelligence",
            "excerpt": a.ai_summary or a.excerpt or a.subtitle or "",
            "url": build_utm_url(a.slug, a.category_name, "email", utm_camp, utm_medium="newsletter"),
        }
        for a in articles
    ]

    if payload.dry_run:
        return {
            "dry_run": True,
            "recipient_count": len(recipients),
            "sample_emails": [r["email"] for r in recipients[:5]],
            "articles_included": len(articles_payload),
        }

    if not recipients:
        raise HTTPException(status_code=400, detail="No eligible active recipients found in this segment.")

    background_tasks.add_task(_dispatch_email_campaign_bg, recipients, payload, articles_payload)
    return {
        "status": "queued",
        "recipient_count": len(recipients),
        "articles_included": len(articles_payload),
    }
