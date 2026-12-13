"""Weekly Growth Intelligence Advisor: pure SQL analytics + 1 weekly Gemini recommendation call."""
import json
import os
from datetime import datetime, timezone

import httpx
from sqlalchemy.orm import Session

from app.models import models
from app.services.growth.llm import call_growth_llm_json
from app.services.growth.prompts import WEEKLY_GROWTH_ADVISOR_PROMPT


TRACKING_SERVICE_URL = os.environ.get("TRACKING_SERVICE_URL", "http://tracking_service:8003")
STATE_KEY = "growth_insights"


async def fetch_tracking_summary(days: int = 30) -> dict:
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            resp = await client.get(f"{TRACKING_SERVICE_URL}/analytics/growth-summary", params={"days": days})
            if resp.status_code == 200:
                return resp.json()
    except Exception as e:
        print(f"[GROWTH ADVISOR] Failed fetching tracking summary: {e}")
    return {
        "days": days,
        "summary": {
            "total_views": 0,
            "unique_visitors": 0,
            "returning_visitors": 0,
            "returning_rate": 0.0,
            "engaged_reads": 0,
            "engagement_rate": 0.0,
            "share_clicks": 0,
            "newsletter_signups": 0,
            "account_signups": 0,
            "total_signups": 0,
            "signup_conversion_rate": 0.0,
            "avg_duration_seconds": 0.0,
        },
        "by_channel": [],
        "by_category": [],
        "by_campaign": [],
        "top_content": [],
        "daily_trend": [],
    }


def get_cached_insights(db: Session) -> dict:
    row = db.query(models.AutomationState).filter(models.AutomationState.key == STATE_KEY).first()
    if row and isinstance(row.value, dict):
        return row.value
    return {
        "updated_at": None,
        "executive_note": "No weekly intelligence report run yet. Collect UTM traffic and click 'Run Strategy Advisor'.",
        "top_winning_pair": "Pending initial traffic data",
        "recommendations": [
            "Connect at least Telegram or X credentials to start measurable UTM distribution.",
            "Monitor Engaged Reads (>=30s) and Account Signups rather than raw clicks.",
        ],
        "channel_weights": {"telegram": 1.0, "x": 1.0, "linkedin": 1.0, "instagram": 1.0, "bluesky": 1.0},
    }


async def run_weekly_advisor(db: Session, days: int = 30) -> dict:
    data = await fetch_tracking_summary(days=days)
    insight = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "executive_note": "Metrics aggregated via SQL.",
        "top_winning_pair": "Insufficient data yet",
        "recommendations": ["Continue publishing high-signal explainers and collecting UTM referrals."],
        "channel_weights": {"telegram": 1.0, "x": 1.0, "linkedin": 1.0, "instagram": 1.0, "bluesky": 1.0},
    }

    prompt = WEEKLY_GROWTH_ADVISOR_PROMPT.format(
        days=days,
        summary_json=json.dumps(data.get("summary", {})),
        channels_json=json.dumps(data.get("by_channel", [])),
        categories_json=json.dumps(data.get("by_category", [])),
        top_content_json=json.dumps(data.get("top_content", [])[:5]),
    )
    res = await call_growth_llm_json(prompt, temperature=0.4, timeout_seconds=25.0)
    if isinstance(res, dict) and "recommendations" in res:
        insight.update(res)
        insight["updated_at"] = datetime.now(timezone.utc).isoformat()

    row = db.query(models.AutomationState).filter(models.AutomationState.key == STATE_KEY).first()
    if not row:
        row = models.AutomationState(key=STATE_KEY, value=insight)
        db.add(row)
    else:
        row.value = insight
    db.commit()
    return insight
