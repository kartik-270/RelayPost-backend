"""
Usage tracking models.
Each row represents a rolling window counter for a (user, feature) pair.
"""
import uuid
from datetime import datetime
from sqlalchemy import Column, String, Integer, DateTime, Boolean
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func
from app.core.database import Base


class UsageRecord(Base):
    """
    Rolling usage counter.
    For AI features: window_type='rolling_24h', window refreshes continuously.
    For other caps:  window_type='monthly', window resets on 1st of each month.
    """
    __tablename__ = "usage_records"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, index=True)
    user_id = Column(String, index=True, nullable=False)        # UUID string

    # feature identifiers match TIER_LIMITS keys
    feature = Column(String, index=True, nullable=False)
    # e.g. ai_summary | ask_ai | cross_article | research_mode
    #      weekly_report | bookmarks | followed_topics | export

    window_type = Column(String, nullable=False)                # rolling_24h | monthly
    count = Column(Integer, default=0, nullable=False)
    window_start = Column(DateTime(timezone=True), nullable=False)
    window_end = Column(DateTime(timezone=True), nullable=False)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now(), server_default=func.now())


class GrowthEvent(Base):
    """
    Privacy-safe first-party attribution and engagement event.
    Stores anonymous session UUID (no PII) + UTM parameters + conversion milestones.
    """
    __tablename__ = "growth_events"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4, index=True)
    anon_session_id = Column(String, index=True, nullable=False)
    user_id = Column(String, index=True, nullable=True)

    # page_view | engaged_read | share_click | newsletter_signup | account_signup
    event_type = Column(String, index=True, nullable=False)
    content_type = Column(String, nullable=True)  # article | news | page
    content_id = Column(String, index=True, nullable=True)
    slug = Column(String, index=True, nullable=True)
    category = Column(String, index=True, nullable=True)

    utm_source = Column(String, index=True, nullable=True)
    utm_medium = Column(String, nullable=True)
    utm_campaign = Column(String, index=True, nullable=True)
    utm_content = Column(String, nullable=True)
    referrer_domain = Column(String, nullable=True)

    duration_seconds = Column(Integer, default=0, nullable=False)
    is_returning = Column(Boolean, default=False, nullable=False)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)
