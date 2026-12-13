"""
Tier limits configuration and usage CRUD for tracking_service.

FREE limits are per-month to motivate upgrades.
PLUS limits are per rolling 24h for AI features.
PRO: -1 = unlimited.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional
from sqlalchemy.orm import Session
from sqlalchemy import and_, func, case, distinct
from app.models import models


# ── limit definitions ─────────────────────────────────────────────────────────
# -1 = unlimited, 0 = blocked entirely

TIER_LIMITS = {
    "free": {
        "ai_summary":       {"limit": 10,  "window": "monthly"},    # 10/month → motivates upgrade
        "ask_ai":           {"limit": 5,   "window": "monthly"},    # 5 questions/month
        "cross_article":    {"limit": 0,   "window": "monthly"},    # blocked
        "research_mode":    {"limit": 0,   "window": "monthly"},    # blocked
        "weekly_report":    {"limit": 0,   "window": "monthly"},    # blocked (preview only)
        "bookmarks":        {"limit": 20,  "window": "monthly"},    # 20 total cap
        "followed_topics":  {"limit": 5,   "window": "none"},       # hard cap, no reset
        "export":           {"limit": 0,   "window": "monthly"},    # blocked
        "news_ai_summary":  {"limit": 5,   "window": "monthly"},    # 5 news AI summaries/month
    },
    "plus": {
        "ai_summary":       {"limit": 40,  "window": "rolling_24h"},  # slightly reduced
        "ask_ai":           {"limit": 25,  "window": "rolling_24h"},  # slightly reduced
        "cross_article":    {"limit": 0,   "window": "rolling_24h"},  # blocked
        "research_mode":    {"limit": 0,   "window": "rolling_24h"},  # blocked
        "weekly_report":    {"limit": -1,  "window": "rolling_24h"},  # unlimited
        "bookmarks":        {"limit": -1,  "window": "none"},          # unlimited
        "followed_topics":  {"limit": -1,  "window": "none"},          # unlimited
        "export":           {"limit": -1,  "window": "rolling_24h"},  # markdown only (enforced by endpoint)
        "news_ai_summary":  {"limit": 40,  "window": "rolling_24h"},
    },
    "pro": {
        "ai_summary":       {"limit": -1,  "window": "rolling_24h"},  # unlimited
        "ask_ai":           {"limit": -1,  "window": "rolling_24h"},
        "cross_article":    {"limit": -1,  "window": "rolling_24h"},
        "research_mode":    {"limit": 30,  "window": "monthly"},       # 30/month soft cap
        "weekly_report":    {"limit": -1,  "window": "rolling_24h"},
        "bookmarks":        {"limit": -1,  "window": "none"},
        "followed_topics":  {"limit": -1,  "window": "none"},
        "export":           {"limit": -1,  "window": "rolling_24h"},
        "news_ai_summary":  {"limit": -1,  "window": "rolling_24h"},
    },
}


def _now():
    return datetime.now(timezone.utc)


def _get_window_bounds(window_type: str):
    now = _now()
    if window_type == "rolling_24h":
        return now, now + timedelta(hours=24)
    elif window_type == "monthly":
        # First of current month to first of next month
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if start.month == 12:
            end = start.replace(year=start.year + 1, month=1)
        else:
            end = start.replace(month=start.month + 1)
        return start, end
    else:  # "none" — no windowed limit, permanent
        return now, now + timedelta(days=36500)  # ~100 years


def _get_current_count(db: Session, user_id: str, feature: str, window_type: str) -> int:
    """Sum usage within the active window."""
    now = _now()
    if window_type == "rolling_24h":
        cutoff = now - timedelta(hours=24)
        records = db.query(models.UsageRecord).filter(
            and_(
                models.UsageRecord.user_id == user_id,
                models.UsageRecord.feature == feature,
                models.UsageRecord.window_start >= cutoff,
            )
        ).all()
    elif window_type == "monthly":
        start, _ = _get_window_bounds("monthly")
        records = db.query(models.UsageRecord).filter(
            and_(
                models.UsageRecord.user_id == user_id,
                models.UsageRecord.feature == feature,
                models.UsageRecord.window_start >= start,
            )
        ).all()
    else:
        records = db.query(models.UsageRecord).filter(
            and_(
                models.UsageRecord.user_id == user_id,
                models.UsageRecord.feature == feature,
            )
        ).all()
    return sum(r.count for r in records)


# ── public CRUD functions ─────────────────────────────────────────────────────

def check_limit(db: Session, user_id: str, feature: str, tier: str) -> dict:
    """
    Returns:
      allowed: bool — can the user use this feature?
      remaining: int — how many uses left (-1 = unlimited)
      limit: int — max allowed (-1 = unlimited)
      reset_at: str | None — when the window resets
    """
    limits = TIER_LIMITS.get(tier, TIER_LIMITS["free"])
    feature_cfg = limits.get(feature)

    if feature_cfg is None:
        return {"allowed": False, "remaining": 0, "limit": 0, "reset_at": None, "reason": "unknown_feature"}

    limit = feature_cfg["limit"]
    window = feature_cfg["window"]

    # Blocked feature
    if limit == 0:
        return {"allowed": False, "remaining": 0, "limit": 0, "used": 0, "window": window, "reset_at": None, "reason": "tier_blocked"}

    # Unlimited
    if limit == -1:
        return {"allowed": True, "remaining": -1, "limit": -1, "used": 0, "window": window, "reset_at": None}

    # Check current usage
    current = _get_current_count(db, user_id, feature, window)
    remaining = max(0, limit - current)
    _, window_end = _get_window_bounds(window)

    return {
        "allowed": current < limit,
        "remaining": remaining,
        "limit": limit,
        "used": current,
        "window": window,
        "reset_at": window_end.isoformat() if window != "none" else None,
    }


def track_usage(db: Session, user_id: str, feature: str, tier: str, count: int = 1) -> dict:
    """
    Record `count` uses of `feature` by `user_id`.
    Returns the new check_limit result after tracking.
    """
    limits = TIER_LIMITS.get(tier, TIER_LIMITS["free"])
    feature_cfg = limits.get(feature, {})
    window = feature_cfg.get("window", "rolling_24h")

    now = _now()
    _, window_end = _get_window_bounds(window)

    record = models.UsageRecord(
        user_id=user_id,
        feature=feature,
        window_type=window,
        count=count,
        window_start=now,
        window_end=window_end,
    )
    db.add(record)
    db.commit()

    return check_limit(db, user_id, feature, tier)


def get_usage_status(db: Session, user_id: str, tier: str) -> dict:
    """Full usage snapshot across all features for the given tier."""
    limits = TIER_LIMITS.get(tier, TIER_LIMITS["free"])
    status = {}
    for feature in limits:
        status[feature] = check_limit(db, user_id, feature, tier)
    return {"user_id": user_id, "tier": tier, "features": status}


# ── Growth & First-Party Attribution ──────────────────────────────────────────

ALLOWED_GROWTH_EVENTS = {
    "page_view",
    "engaged_read",
    "share_click",
    "newsletter_signup",
    "account_signup",
}


def _clean_str(val: Optional[str], max_len: int = 120) -> Optional[str]:
    if not val:
        return None
    cleaned = val.strip()[:max_len]
    return cleaned or None


def record_growth_event(db: Session, data: dict) -> dict:
    """Persist an anonymous attribution or conversion event."""
    event_type = (data.get("event_type") or "").strip().lower()
    if event_type not in ALLOWED_GROWTH_EVENTS:
        return {"recorded": False, "reason": "unsupported_event_type"}

    anon_id = _clean_str(data.get("anon_session_id"), 80) or "unknown"
    event = models.GrowthEvent(
        anon_session_id=anon_id,
        user_id=_clean_str(data.get("user_id"), 80),
        event_type=event_type,
        content_type=_clean_str(data.get("content_type"), 32),
        content_id=_clean_str(data.get("content_id"), 120),
        slug=_clean_str(data.get("slug"), 240),
        category=_clean_str(data.get("category"), 80),
        utm_source=_clean_str(data.get("utm_source"), 80),
        utm_medium=_clean_str(data.get("utm_medium"), 80),
        utm_campaign=_clean_str(data.get("utm_campaign"), 120),
        utm_content=_clean_str(data.get("utm_content"), 120),
        referrer_domain=_clean_str(data.get("referrer_domain"), 120),
        duration_seconds=max(0, min(int(data.get("duration_seconds") or 0), 7200)),
        is_returning=bool(data.get("is_returning", False)),
    )
    db.add(event)
    db.commit()
    return {"recorded": True, "id": str(event.id)}


def get_growth_analytics_summary(db: Session, days: int = 30) -> dict:
    """Aggregate first-party traffic, engagement, and conversion metrics."""
    days = max(1, min(days, 180))
    cutoff = _now() - timedelta(days=days)
    base_filter = models.GrowthEvent.created_at >= cutoff

    totals_row = db.query(
        func.sum(case((models.GrowthEvent.event_type == "page_view", 1), else_=0)).label("views"),
        func.count(distinct(models.GrowthEvent.anon_session_id)).label("unique_visitors"),
        func.count(distinct(case((models.GrowthEvent.is_returning == True, models.GrowthEvent.anon_session_id), else_=None))).label("returning_visitors"),
        func.sum(case((models.GrowthEvent.event_type == "engaged_read", 1), else_=0)).label("engaged_reads"),
        func.sum(case((models.GrowthEvent.event_type == "share_click", 1), else_=0)).label("share_clicks"),
        func.sum(case((models.GrowthEvent.event_type == "newsletter_signup", 1), else_=0)).label("newsletter_signups"),
        func.sum(case((models.GrowthEvent.event_type == "account_signup", 1), else_=0)).label("account_signups"),
        func.avg(case((models.GrowthEvent.duration_seconds > 0, models.GrowthEvent.duration_seconds), else_=None)).label("avg_duration"),
    ).filter(base_filter).first()

    views = int(totals_row.views or 0)
    unique_visitors = int(totals_row.unique_visitors or 0)
    returning_visitors = int(totals_row.returning_visitors or 0)
    engaged_reads = int(totals_row.engaged_reads or 0)
    share_clicks = int(totals_row.share_clicks or 0)
    newsletter_signups = int(totals_row.newsletter_signups or 0)
    account_signups = int(totals_row.account_signups or 0)
    total_signups = newsletter_signups + account_signups

    channel_expr = func.coalesce(
        func.nullif(models.GrowthEvent.utm_source, ""),
        func.nullif(models.GrowthEvent.referrer_domain, ""),
        "direct",
    )
    channel_rows = (
        db.query(
            channel_expr.label("channel"),
            func.sum(case((models.GrowthEvent.event_type == "page_view", 1), else_=0)).label("views"),
            func.count(distinct(models.GrowthEvent.anon_session_id)).label("unique_visitors"),
            func.sum(case((models.GrowthEvent.event_type == "engaged_read", 1), else_=0)).label("engaged_reads"),
            func.sum(case((models.GrowthEvent.event_type.in_(["newsletter_signup", "account_signup"]), 1), else_=0)).label("signups"),
            func.sum(case((models.GrowthEvent.event_type == "share_click", 1), else_=0)).label("shares"),
        )
        .filter(base_filter)
        .group_by(channel_expr)
        .order_by(func.sum(case((models.GrowthEvent.event_type == "page_view", 1), else_=0)).desc())
        .limit(15)
        .all()
    )

    by_channel = []
    for row in channel_rows:
        c_views = int(row.views or 0)
        c_engaged = int(row.engaged_reads or 0)
        c_signups = int(row.signups or 0)
        by_channel.append({
            "channel": row.channel,
            "views": c_views,
            "unique_visitors": int(row.unique_visitors or 0),
            "engaged_reads": c_engaged,
            "signups": c_signups,
            "shares": int(row.shares or 0),
            "engagement_rate": round((c_engaged / c_views) * 100, 1) if c_views else 0.0,
            "signup_rate": round((c_signups / c_views) * 100, 2) if c_views else 0.0,
        })

    category_expr = func.coalesce(func.nullif(models.GrowthEvent.category, ""), "General")
    category_rows = (
        db.query(
            category_expr.label("category"),
            func.sum(case((models.GrowthEvent.event_type == "page_view", 1), else_=0)).label("views"),
            func.sum(case((models.GrowthEvent.event_type == "engaged_read", 1), else_=0)).label("engaged_reads"),
            func.sum(case((models.GrowthEvent.event_type.in_(["newsletter_signup", "account_signup"]), 1), else_=0)).label("signups"),
        )
        .filter(base_filter)
        .group_by(category_expr)
        .order_by(func.sum(case((models.GrowthEvent.event_type == "page_view", 1), else_=0)).desc())
        .limit(12)
        .all()
    )

    by_category = [
        {
            "category": row.category,
            "views": int(row.views or 0),
            "engaged_reads": int(row.engaged_reads or 0),
            "signups": int(row.signups or 0),
        }
        for row in category_rows
    ]

    campaign_rows = (
        db.query(
            models.GrowthEvent.utm_campaign.label("campaign"),
            models.GrowthEvent.utm_source.label("source"),
            func.sum(case((models.GrowthEvent.event_type == "page_view", 1), else_=0)).label("views"),
            func.sum(case((models.GrowthEvent.event_type == "engaged_read", 1), else_=0)).label("engaged_reads"),
            func.sum(case((models.GrowthEvent.event_type.in_(["newsletter_signup", "account_signup"]), 1), else_=0)).label("signups"),
        )
        .filter(base_filter, models.GrowthEvent.utm_campaign.isnot(None), models.GrowthEvent.utm_campaign != "")
        .group_by(models.GrowthEvent.utm_campaign, models.GrowthEvent.utm_source)
        .order_by(func.sum(case((models.GrowthEvent.event_type == "page_view", 1), else_=0)).desc())
        .limit(15)
        .all()
    )

    by_campaign = [
        {
            "campaign": row.campaign,
            "source": row.source or "unknown",
            "views": int(row.views or 0),
            "engaged_reads": int(row.engaged_reads or 0),
            "signups": int(row.signups or 0),
        }
        for row in campaign_rows
    ]

    top_content_rows = (
        db.query(
            models.GrowthEvent.slug.label("slug"),
            models.GrowthEvent.content_type.label("content_type"),
            func.max(models.GrowthEvent.category).label("category"),
            func.sum(case((models.GrowthEvent.event_type == "page_view", 1), else_=0)).label("views"),
            func.sum(case((models.GrowthEvent.event_type == "engaged_read", 1), else_=0)).label("engaged_reads"),
            func.sum(case((models.GrowthEvent.event_type.in_(["newsletter_signup", "account_signup"]), 1), else_=0)).label("signups"),
        )
        .filter(base_filter, models.GrowthEvent.slug.isnot(None), models.GrowthEvent.slug != "")
        .group_by(models.GrowthEvent.slug, models.GrowthEvent.content_type)
        .order_by(func.sum(case((models.GrowthEvent.event_type == "page_view", 1), else_=0)).desc())
        .limit(10)
        .all()
    )

    top_content = [
        {
            "slug": row.slug,
            "content_type": row.content_type or "article",
            "category": row.category or "General",
            "views": int(row.views or 0),
            "engaged_reads": int(row.engaged_reads or 0),
            "signups": int(row.signups or 0),
        }
        for row in top_content_rows
    ]

    # Daily trend in Python across bounded recent rows for DB portability (Postgres & SQLite tests)
    trend_days = min(days, 30)
    trend_cutoff = (_now() - timedelta(days=trend_days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    recent_events = (
        db.query(models.GrowthEvent.event_type, models.GrowthEvent.created_at)
        .filter(models.GrowthEvent.created_at >= trend_cutoff)
        .all()
    )
    trend_map = {}
    for offset in range(trend_days):
        d = (trend_cutoff + timedelta(days=offset)).date().isoformat()
        trend_map[d] = {"date": d, "views": 0, "engaged_reads": 0, "signups": 0}
    for ev_type, ts in recent_events:
        if not ts:
            continue
        d_str = ts.astimezone(timezone.utc).date().isoformat() if ts.tzinfo else ts.date().isoformat()
        if d_str in trend_map:
            if ev_type == "page_view":
                trend_map[d_str]["views"] += 1
            elif ev_type == "engaged_read":
                trend_map[d_str]["engaged_reads"] += 1
            elif ev_type in ("newsletter_signup", "account_signup"):
                trend_map[d_str]["signups"] += 1

    return {
        "days": days,
        "summary": {
            "total_views": views,
            "unique_visitors": unique_visitors,
            "returning_visitors": returning_visitors,
            "returning_rate": round((returning_visitors / unique_visitors) * 100, 1) if unique_visitors else 0.0,
            "engaged_reads": engaged_reads,
            "engagement_rate": round((engaged_reads / views) * 100, 1) if views else 0.0,
            "share_clicks": share_clicks,
            "newsletter_signups": newsletter_signups,
            "account_signups": account_signups,
            "total_signups": total_signups,
            "signup_conversion_rate": round((total_signups / unique_visitors) * 100, 2) if unique_visitors else 0.0,
            "avg_duration_seconds": round(float(totals_row.avg_duration or 0), 1),
        },
        "by_channel": by_channel,
        "by_category": by_category,
        "by_campaign": by_campaign,
        "top_content": top_content,
        "daily_trend": list(trend_map.values()),
    }


def prune_old_growth_events(db: Session, days: int = 90) -> int:
    """Keep tracking_db compact by deleting raw attribution events older than `days`."""
    cutoff = _now() - timedelta(days=max(7, days))
    deleted = db.query(models.GrowthEvent).filter(models.GrowthEvent.created_at < cutoff).delete()
    db.commit()
    return int(deleted or 0)
