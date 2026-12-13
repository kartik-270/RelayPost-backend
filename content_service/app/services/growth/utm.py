"""UTM URL builder, category slug normalizer, and HMAC opt-out token helpers."""
import hashlib
import hmac
import os
import re
from typing import Optional
from urllib.parse import urlencode


FRONTEND_URL = (os.environ.get("FRONTEND_URL") or os.environ.get("CORS_ORIGINS") or "https://relaypost.me").split(",")[0].strip()
INTERNAL_SECRET = os.environ.get("INTERNAL_SECRET") or "relaypost-internal"

CATEGORY_SLUG_MAP = {
    "technology": "technology",
    "technology-innovation": "technology",
    "global": "global",
    "world-news": "global",
    "science-health": "science-health",
    "science-nature": "science-health",
    "health-medicine": "science-health",
    "psychology-behavior": "science-health",
    "lifestyle-culture": "lifestyle-culture",
    "society-culture": "lifestyle-culture",
    "sports": "sports",
    "business-economy": "business-economy",
    "economics-money": "business-economy",
    "professionals-careers": "professionals-careers",
    "business-work": "professionals-careers",
    "environment-energy": "environment",
    "food-agriculture": "food-agriculture",
    "education-learning": "education-learning",
    "arts-entertainment": "arts-entertainment",
    "arts-design-media": "arts-entertainment",
    "travel-places": "travel-places",
    "history-ideas": "history-ideas",
}


def category_slug(category_name: Optional[str]) -> str:
    if not category_name:
        return "article"
    raw = re.sub(r"[^a-z0-9]+", "-", category_name.lower().replace("&", "and")).strip("-")
    raw_no_and = re.sub(r"[^a-z0-9]+", "-", category_name.lower().replace("&", "")).strip("-")
    return CATEGORY_SLUG_MAP.get(raw) or CATEGORY_SLUG_MAP.get(raw_no_and) or raw or "article"


def article_canonical_path(slug: str, category_name: Optional[str] = None) -> str:
    cat = category_slug(category_name)
    return f"/{cat}/{slug}" if cat and cat != "article" else f"/article/{slug}"


def build_utm_url(
    slug: str,
    category_name: Optional[str],
    utm_source: str,
    utm_campaign: str,
    utm_medium: str = "social",
    utm_content: Optional[str] = None,
    base_url: Optional[str] = None,
) -> str:
    root = (base_url or FRONTEND_URL or "https://relaypost.me").rstrip("/")
    path = article_canonical_path(slug, category_name)
    params = {
        "utm_source": utm_source,
        "utm_medium": utm_medium,
        "utm_campaign": utm_campaign,
    }
    if utm_content:
        params["utm_content"] = utm_content
    return f"{root}{path}?{urlencode(params)}"


def sign_opt_out_token(identifier: str) -> str:
    """Create a compact HMAC-SHA256 signature for unsubscribe links."""
    sig = hmac.new(
        INTERNAL_SECRET.encode("utf-8"),
        identifier.strip().lower().encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return sig[:24]


def verify_opt_out_token(identifier: str, token: Optional[str]) -> bool:
    if not token:
        return False
    expected = sign_opt_out_token(identifier)
    return hmac.compare_digest(expected, token.strip())
