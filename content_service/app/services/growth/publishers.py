"""
Zero-cost pure-httpx channel publishers + stdlib OAuth 1.0a signing for X.
Zero extra Python packages required.
"""
import base64
import hashlib
import hmac
import html
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote

import httpx
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.models import models


AUTO_PUBLISH_CHANNELS = {"telegram", "x", "bluesky", "linkedin", "instagram"}
MANUAL_ONLY_CHANNELS = {"reddit", "quora", "shorts_script", "newsletter"}
CHANNEL_COOLDOWN_HOURS = int(os.environ.get("GROWTH_CHANNEL_COOLDOWN_HOURS") or "4")
ARTICLE_DEDUP_DAYS = int(os.environ.get("GROWTH_ARTICLE_DEDUP_DAYS") or "14")
X_OAUTH2_STATE_KEY = "x_oauth2_tokens"


def _has_x_oauth2() -> bool:
    return bool(
        os.getenv("X_OAUTH2_ACCESS_TOKEN")
        or (os.getenv("X_CLIENT_ID") and os.getenv("X_OAUTH2_REFRESH_TOKEN"))
    )


def _has_x_oauth1() -> bool:
    return bool(
        os.getenv("X_API_KEY")
        and os.getenv("X_API_SECRET")
        and os.getenv("X_ACCESS_TOKEN")
        and os.getenv("X_ACCESS_SECRET")
    )


def get_channel_readiness() -> dict:
    """Report which channels have credentials configured (never exposes secret values)."""
    return {
        "telegram": bool(os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID")),
        "x": _has_x_oauth2() or _has_x_oauth1(),
        "bluesky": bool(os.getenv("BLUESKY_HANDLE") and os.getenv("BLUESKY_APP_PASSWORD")),
        "linkedin": bool(os.getenv("LINKEDIN_ACCESS_TOKEN") and os.getenv("LINKEDIN_AUTHOR_URN")),
        "instagram": bool(os.getenv("META_ACCESS_TOKEN") and os.getenv("META_IG_USER_ID")),
        "youtube_discovery": bool(os.getenv("YOUTUBE_API_KEY")),
        "tavily_discovery": bool(os.getenv("TAVILY_API_KEY")),
        "email_smtp": bool(os.getenv("SMTP_PASSWORD") or os.getenv("AUTH_SERVICE_URL")),
    }


def _pct_encode(val: str) -> str:
    return quote(str(val), safe="~")


def _oauth1_header(method: str, url: str, consumer_key: str, consumer_secret: str, token: str, token_secret: str) -> str:
    oauth_params = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(int(time.time())),
        "oauth_token": token,
        "oauth_version": "1.0",
    }
    param_str = "&".join(f"{_pct_encode(k)}={_pct_encode(v)}" for k, v in sorted(oauth_params.items()))
    base_str = f"{method.upper()}&{_pct_encode(url)}&{_pct_encode(param_str)}"
    signing_key = f"{_pct_encode(consumer_secret)}&{_pct_encode(token_secret)}"
    digest = hmac.new(signing_key.encode("utf-8"), base_str.encode("utf-8"), hashlib.sha1).digest()
    oauth_params["oauth_signature"] = base64.b64encode(digest).decode("utf-8")
    header_parts = ", ".join(f'{_pct_encode(k)}="{_pct_encode(v)}"' for k, v in sorted(oauth_params.items()))
    return f"OAuth {header_parts}"


async def publish_telegram(asset: models.GrowthAsset) -> tuple[bool, Optional[str], Optional[str]]:
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not bot_token or not chat_id:
        return False, None, "missing_credentials:TELEGRAM"

    p = asset.payload or {}
    headline = html.escape(p.get("headline", ""))
    bullets = p.get("bullets") or []
    cta = html.escape(p.get("cta", "Read on RelayPost"))
    url = p.get("url") or asset.utm_url

    bullet_lines = "\n".join(f"• {html.escape(str(b))}" for b in bullets[:4])
    caption = f"<b>{headline}</b>\n\n{bullet_lines}\n\n<a href=\"{html.escape(url)}\">{cta} →</a>"
    if len(caption) > 1000 and asset.media_url:
        caption = caption[:980] + "..."

    base_api = f"https://api.telegram.org/bot{bot_token}"
    async with httpx.AsyncClient(timeout=15.0) as client:
        if asset.media_url and asset.media_url.startswith("http"):
            resp = await client.post(
                f"{base_api}/sendPhoto",
                json={"chat_id": chat_id, "photo": asset.media_url, "caption": caption, "parse_mode": "HTML"},
            )
        else:
            resp = await client.post(
                f"{base_api}/sendMessage",
                json={"chat_id": chat_id, "text": caption, "parse_mode": "HTML", "disable_web_page_preview": False},
            )
        if resp.status_code == 200:
            data = resp.json()
            msg_id = str(data.get("result", {}).get("message_id", ""))
            return True, msg_id, None
        return False, None, f"Telegram {resp.status_code}: {resp.text[:180]}"


async def _get_x_oauth2_bearer(client: httpx.AsyncClient, force_refresh: bool = False) -> tuple[Optional[str], Optional[str]]:
    """
    Resolve an X OAuth 2.0 Bearer access token, automatically refreshing & persisting
    rotated refresh tokens in content_db.automation_state ('x_oauth2_tokens').
    """
    client_id = (os.getenv("X_CLIENT_ID") or "").strip()
    client_secret = (os.getenv("X_CLIENT_SECRET") or "").strip()
    env_access = (os.getenv("X_OAUTH2_ACCESS_TOKEN") or "").strip()
    env_refresh = (os.getenv("X_OAUTH2_REFRESH_TOKEN") or "").strip()

    now_ts = int(time.time())
    db = SessionLocal()
    try:
        row = db.query(models.AutomationState).filter(models.AutomationState.key == X_OAUTH2_STATE_KEY).first()
        state = row.value if row and isinstance(row.value, dict) else {}

        # If user updated .env seed tokens, reset state cleanly
        if state.get("seed_refresh") != env_refresh or state.get("seed_access") != env_access:
            state = {
                "access_token": env_access,
                "refresh_token": env_refresh,
                "expires_at": now_ts + 6000 if env_access else 0,
                "seed_refresh": env_refresh,
                "seed_access": env_access,
            }

        access_token = state.get("access_token") or ""
        refresh_token = state.get("refresh_token") or env_refresh
        expires_at = int(state.get("expires_at") or 0)

        if not force_refresh and access_token and (expires_at == 0 or expires_at > now_ts + 60):
            return access_token, None

        if not refresh_token or not client_id:
            if access_token and not force_refresh:
                return access_token, None
            return None, "missing_x_oauth2_refresh_credentials"

        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        form_data = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
        }
        if client_secret:
            basic = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("utf-8")
            headers["Authorization"] = f"Basic {basic}"

        tok_resp = await client.post("https://api.x.com/2/oauth2/token", data=form_data, headers=headers)
        if tok_resp.status_code != 200:
            return None, f"X OAuth2 refresh {tok_resp.status_code}: {tok_resp.text[:180]}"

        tok_json = tok_resp.json()
        new_access = tok_json.get("access_token")
        new_refresh = tok_json.get("refresh_token") or refresh_token
        expires_in = int(tok_json.get("expires_in") or 7200)
        new_state = {
            "access_token": new_access,
            "refresh_token": new_refresh,
            "expires_at": now_ts + max(120, expires_in - 60),
            "seed_refresh": env_refresh,
            "seed_access": env_access,
        }
        if not row:
            db.add(models.AutomationState(key=X_OAUTH2_STATE_KEY, value=new_state))
        else:
            row.value = new_state
        db.commit()
        return new_access, None
    finally:
        db.close()


async def publish_x_thread(asset: models.GrowthAsset) -> tuple[bool, Optional[str], Optional[str]]:
    use_oauth2 = _has_x_oauth2()
    use_oauth1 = _has_x_oauth1()
    if not use_oauth2 and not use_oauth1:
        return False, None, "missing_credentials:X"

    p = asset.payload or {}
    tweets = p.get("thread") or ([p.get("text")] if p.get("text") else [])
    if not tweets:
        return False, None, "empty_thread"

    first_id = None
    reply_to = None
    async with httpx.AsyncClient(timeout=15.0) as client:
        if use_oauth2:
            endpoint = "https://api.x.com/2/tweets"
            bearer, tok_err = await _get_x_oauth2_bearer(client, force_refresh=False)
            if not bearer:
                return False, None, tok_err or "missing_credentials:X_OAUTH2"

            for t in tweets[:5]:
                body = {"text": str(t)[:280]}
                if reply_to:
                    body["reply"] = {"in_reply_to_tweet_id": reply_to}
                resp = await client.post(endpoint, json=body, headers={"Authorization": f"Bearer {bearer}"})
                if resp.status_code == 401:
                    new_bearer, ref_err = await _get_x_oauth2_bearer(client, force_refresh=True)
                    if not new_bearer:
                        return False, first_id, ref_err or "X OAuth2 401 refresh failed"
                    bearer = new_bearer
                    resp = await client.post(endpoint, json=body, headers={"Authorization": f"Bearer {bearer}"})
                if resp.status_code not in (200, 201):
                    return False, first_id, f"X {resp.status_code}: {resp.text[:180]}"
                tid = resp.json().get("data", {}).get("id")
                if not first_id:
                    first_id = tid
                reply_to = tid
            return True, first_id, None

        # Legacy OAuth 1.0a fallback (for pre-Dec 2026 X apps)
        ck = os.getenv("X_API_KEY")
        cs = os.getenv("X_API_SECRET")
        at = os.getenv("X_ACCESS_TOKEN")
        ats = os.getenv("X_ACCESS_SECRET")
        endpoint = "https://api.twitter.com/2/tweets"
        for t in tweets[:5]:
            body = {"text": str(t)[:280]}
            if reply_to:
                body["reply"] = {"in_reply_to_tweet_id": reply_to}
            auth_hdr = _oauth1_header("POST", endpoint, ck, cs, at, ats)
            resp = await client.post(endpoint, json=body, headers={"Authorization": auth_hdr})
            if resp.status_code not in (200, 201):
                return False, first_id, f"X {resp.status_code}: {resp.text[:180]}"
            tid = resp.json().get("data", {}).get("id")
            if not first_id:
                first_id = tid
            reply_to = tid
        return True, first_id, None


async def publish_bluesky(asset: models.GrowthAsset) -> tuple[bool, Optional[str], Optional[str]]:
    handle = os.getenv("BLUESKY_HANDLE")
    app_pw = os.getenv("BLUESKY_APP_PASSWORD")
    if not handle or not app_pw:
        return False, None, "missing_credentials:BLUESKY"

    p = asset.payload or {}
    text = (p.get("post") or p.get("text") or "").strip()[:300]
    if not text:
        return False, None, "empty_post"

    async with httpx.AsyncClient(timeout=15.0) as client:
        sess = await client.post(
            "https://bsky.social/xrpc/com.atproto.server.createSession",
            json={"identifier": handle, "password": app_pw},
        )
        if sess.status_code != 200:
            return False, None, f"Bluesky auth {sess.status_code}: {sess.text[:150]}"
        sess_data = sess.json()
        access_jwt = sess_data["accessJwt"]
        did = sess_data["did"]

        record = {
            "$type": "app.bsky.feed.post",
            "text": text,
            "createdAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        post_resp = await client.post(
            "https://bsky.social/xrpc/com.atproto.repo.createRecord",
            headers={"Authorization": f"Bearer {access_jwt}"},
            json={"repo": did, "collection": "app.bsky.feed.post", "record": record},
        )
        if post_resp.status_code == 200:
            return True, post_resp.json().get("uri"), None
        return False, None, f"Bluesky {post_resp.status_code}: {post_resp.text[:180]}"


async def publish_linkedin(asset: models.GrowthAsset) -> tuple[bool, Optional[str], Optional[str]]:
    token = os.getenv("LINKEDIN_ACCESS_TOKEN")
    author_urn = os.getenv("LINKEDIN_AUTHOR_URN")
    if not token or not author_urn:
        return False, None, "missing_credentials:LINKEDIN"

    p = asset.payload or {}
    commentary = (p.get("post") or p.get("text") or "").strip()
    if not commentary:
        return False, None, "empty_post"

    body = {
        "author": author_urn,
        "commentary": commentary[:2900],
        "visibility": "PUBLIC",
        "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Restli-Protocol-Version": "2.0.0",
        "LinkedIn-Version": "202405",
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post("https://api.linkedin.com/rest/posts", json=body, headers=headers)
        if resp.status_code in (200, 201):
            return True, resp.headers.get("x-restli-id") or "published", None
        return False, None, f"LinkedIn {resp.status_code}: {resp.text[:180]}"


async def publish_instagram(asset: models.GrowthAsset) -> tuple[bool, Optional[str], Optional[str]]:
    token = os.getenv("META_ACCESS_TOKEN")
    ig_user_id = os.getenv("META_IG_USER_ID")
    if not token or not ig_user_id:
        return False, None, "missing_credentials:INSTAGRAM"

    p = asset.payload or {}
    caption = (p.get("caption") or "").strip()[:2100]
    slides = p.get("slide_image_urls") or []
    image_url = (slides[0] if slides else None) or asset.media_url
    if not image_url or not image_url.startswith("http"):
        return False, None, "instagram_requires_public_image_url"

    graph = f"https://graph.facebook.com/v20.0/{ig_user_id}"
    async with httpx.AsyncClient(timeout=20.0) as client:
        create_resp = await client.post(
            f"{graph}/media",
            data={"image_url": image_url, "caption": caption, "access_token": token},
        )
        if create_resp.status_code != 200:
            return False, None, f"IG container {create_resp.status_code}: {create_resp.text[:180]}"
        creation_id = create_resp.json().get("id")
        pub_resp = await client.post(
            f"{graph}/media_publish",
            data={"creation_id": creation_id, "access_token": token},
        )
        if pub_resp.status_code == 200:
            return True, pub_resp.json().get("id"), None
        return False, None, f"IG publish {pub_resp.status_code}: {pub_resp.text[:180]}"


PUBLISHERS = {
    "telegram": publish_telegram,
    "x": publish_x_thread,
    "bluesky": publish_bluesky,
    "linkedin": publish_linkedin,
    "instagram": publish_instagram,
}


def _passes_pacing_and_dedup(db: Session, asset: models.GrowthAsset) -> Optional[str]:
    now = datetime.now(timezone.utc)
    recent_channel = (
        db.query(models.GrowthAsset)
        .filter(
            models.GrowthAsset.channel == asset.channel,
            models.GrowthAsset.status == "published",
            models.GrowthAsset.published_at >= now - timedelta(hours=CHANNEL_COOLDOWN_HOURS),
        )
        .first()
    )
    if recent_channel:
        return f"channel_cooldown_{CHANNEL_COOLDOWN_HOURS}h"

    if asset.article_id:
        dup = (
            db.query(models.GrowthAsset)
            .filter(
                models.GrowthAsset.article_id == asset.article_id,
                models.GrowthAsset.channel == asset.channel,
                models.GrowthAsset.status == "published",
                models.GrowthAsset.published_at >= now - timedelta(days=ARTICLE_DEDUP_DAYS),
                models.GrowthAsset.id != asset.id,
            )
            .first()
        )
        if dup:
            return f"article_dedup_{ARTICLE_DEDUP_DAYS}d"
    return None


async def dispatch_single_asset(db: Session, asset: models.GrowthAsset, ignore_pacing: bool = False) -> dict:
    """Execute publication for an approved/scheduled asset."""
    if asset.channel in MANUAL_ONLY_CHANNELS:
        asset.status = "manual_ready"
        db.commit()
        return {"status": "manual_ready", "message": "Channel is manual-only; copy from dashboard."}

    publisher = PUBLISHERS.get(asset.channel)
    if not publisher:
        asset.status = "manual_ready"
        db.commit()
        return {"status": "manual_ready", "message": "No automated publisher for this channel."}

    if not ignore_pacing:
        block_reason = _passes_pacing_and_dedup(db, asset)
        if block_reason:
            return {"status": "deferred", "reason": block_reason}

    ok, ext_id, err = await publisher(asset)
    if ok:
        asset.status = "published"
        asset.published_at = datetime.now(timezone.utc)
        asset.external_post_id = ext_id
        asset.error_message = None
        db.commit()
        return {"status": "published", "external_post_id": ext_id}

    if err and err.startswith("missing_credentials:"):
        asset.status = "manual_ready"
        asset.error_message = err
        db.commit()
        return {"status": "manual_ready", "message": err}

    asset.retry_count = (asset.retry_count or 0) + 1
    asset.error_message = err
    if asset.retry_count >= 3:
        asset.status = "failed"
        db.add(
            models.AdminNotification(
                title=f"Growth Publish Failed ({asset.channel})",
                message=f"Asset {asset.id} failed after 3 attempts: {err}",
                type=models.NotificationType.WARNING,
                link="/admin/marketing",
            )
        )
    db.commit()
    return {"status": asset.status, "error": err}


async def run_scheduled_distribution(db: Session) -> dict:
    """Publish due approved/scheduled assets respecting cooldowns."""
    now = datetime.now(timezone.utc)
    due = (
        db.query(models.GrowthAsset)
        .filter(
            models.GrowthAsset.status.in_(["approved", "scheduled"]),
            models.GrowthAsset.retry_count < 3,
            (models.GrowthAsset.scheduled_at.is_(None)) | (models.GrowthAsset.scheduled_at <= now),
        )
        .order_by(models.GrowthAsset.scheduled_at.asc().nullsfirst())
        .limit(10)
        .all()
    )
    published = 0
    deferred = 0
    for asset in due:
        res = await dispatch_single_asset(db, asset, ignore_pacing=False)
        if res.get("status") == "published":
            published += 1
        elif res.get("status") == "deferred":
            deferred += 1
    return {"checked": len(due), "published": published, "deferred": deferred}
