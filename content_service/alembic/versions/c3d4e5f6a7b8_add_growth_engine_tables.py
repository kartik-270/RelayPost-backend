"""add_growth_engine_tables

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
Create Date: 2026-12-13 18:55:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID, JSONB


# revision identifiers, used by Alembic.
revision: str = 'c3d4e5f6a7b8'
down_revision: Union[str, None] = 'b2c3d4e5f6a7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Enhance newsletter_subscriptions with attribution metadata
    op.add_column('newsletter_subscriptions', sa.Column('utm_source', sa.String(), nullable=True))
    op.add_column('newsletter_subscriptions', sa.Column('utm_campaign', sa.String(), nullable=True))
    op.add_column('newsletter_subscriptions', sa.Column('source_slug', sa.String(), nullable=True))
    op.add_column('newsletter_subscriptions', sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False))

    # 1. growth_campaigns
    op.create_table(
        'growth_campaigns',
        sa.Column('id', UUID(as_uuid=True), nullable=False),
        sa.Column('article_id', UUID(as_uuid=True), sa.ForeignKey('articles.id', ondelete='SET NULL'), nullable=True),
        sa.Column('news_article_id', sa.Integer(), nullable=True),
        sa.Column('title', sa.String(), nullable=False),
        sa.Column('category_name', sa.String(), nullable=True),
        sa.Column('utm_campaign', sa.String(), nullable=False),
        sa.Column('status', sa.String(), server_default='active', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_growth_campaigns_id', 'growth_campaigns', ['id'])
    op.create_index('ix_growth_campaigns_article_id', 'growth_campaigns', ['article_id'])
    op.create_index('ix_growth_campaigns_category_name', 'growth_campaigns', ['category_name'])
    op.create_index('ix_growth_campaigns_utm_campaign', 'growth_campaigns', ['utm_campaign'])
    op.create_index('ix_growth_campaigns_created_at', 'growth_campaigns', ['created_at'])

    # 2. growth_assets
    op.create_table(
        'growth_assets',
        sa.Column('id', UUID(as_uuid=True), nullable=False),
        sa.Column('campaign_id', UUID(as_uuid=True), sa.ForeignKey('growth_campaigns.id', ondelete='CASCADE'), nullable=False),
        sa.Column('article_id', UUID(as_uuid=True), sa.ForeignKey('articles.id', ondelete='SET NULL'), nullable=True),
        sa.Column('channel', sa.String(), nullable=False),
        sa.Column('variant_label', sa.String(), server_default='A', nullable=False),
        sa.Column('payload', JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column('media_url', sa.String(), nullable=True),
        sa.Column('utm_url', sa.String(), nullable=False),
        sa.Column('status', sa.String(), server_default='pending_approval', nullable=False),
        sa.Column('scheduled_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('external_post_id', sa.String(), nullable=True),
        sa.Column('retry_count', sa.Integer(), server_default='0', nullable=False),
        sa.Column('error_message', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_growth_assets_id', 'growth_assets', ['id'])
    op.create_index('ix_growth_assets_campaign_id', 'growth_assets', ['campaign_id'])
    op.create_index('ix_growth_assets_article_id', 'growth_assets', ['article_id'])
    op.create_index('ix_growth_assets_channel', 'growth_assets', ['channel'])
    op.create_index('ix_growth_assets_status', 'growth_assets', ['status'])
    op.create_index('ix_growth_assets_scheduled_at', 'growth_assets', ['scheduled_at'])

    # 3. growth_opportunities
    op.create_table(
        'growth_opportunities',
        sa.Column('id', UUID(as_uuid=True), nullable=False),
        sa.Column('opportunity_type', sa.String(), nullable=False),
        sa.Column('platform', sa.String(), nullable=False),
        sa.Column('title_or_name', sa.String(), nullable=False),
        sa.Column('source_url', sa.String(), nullable=False),
        sa.Column('contact_or_handle', sa.String(), nullable=True),
        sa.Column('category_name', sa.String(), nullable=True),
        sa.Column('relevance_score', sa.Float(), server_default='0', nullable=False),
        sa.Column('related_article_id', UUID(as_uuid=True), sa.ForeignKey('articles.id', ondelete='SET NULL'), nullable=True),
        sa.Column('suggested_draft', sa.String(), nullable=True),
        sa.Column('status', sa.String(), server_default='new', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('source_url'),
    )
    op.create_index('ix_growth_opportunities_id', 'growth_opportunities', ['id'])
    op.create_index('ix_growth_opportunities_opportunity_type', 'growth_opportunities', ['opportunity_type'])
    op.create_index('ix_growth_opportunities_platform', 'growth_opportunities', ['platform'])
    op.create_index('ix_growth_opportunities_category_name', 'growth_opportunities', ['category_name'])
    op.create_index('ix_growth_opportunities_status', 'growth_opportunities', ['status'])
    op.create_index('ix_growth_opportunities_created_at', 'growth_opportunities', ['created_at'])


def downgrade() -> None:
    op.drop_table('growth_opportunities')
    op.drop_table('growth_assets')
    op.drop_table('growth_campaigns')
    op.drop_column('newsletter_subscriptions', 'is_active')
    op.drop_column('newsletter_subscriptions', 'source_slug')
    op.drop_column('newsletter_subscriptions', 'utm_campaign')
    op.drop_column('newsletter_subscriptions', 'utm_source')
