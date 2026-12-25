"""Small URL, media, and card normalization helpers for the local Webtoons clone."""

from __future__ import annotations

from urllib.parse import quote, urljoin, urlsplit

ALLOWED_MEDIA_HOSTS = frozenset(
    {
        "webtoon-phinf.pstatic.net",
        "webtoons-static.pstatic.net",
        "ssl.pstatic.net",
    }
)


def clean_text(value: str | None) -> str:
    """Normalize whitespace and treat missing values as an empty string."""
    if value is None:
        return ""
    return " ".join(str(value).split())


def absolute_url(base: str, href: str | None) -> str | None:
    """Resolve *href* against *base*, allowing only absolute http(s) results."""
    if not isinstance(href, str):
        return None
    raw = href.strip()
    if not raw or raw.startswith("#"):
        return None
    lowered = raw.lower()
    if lowered.startswith(("javascript:", "data:", "mailto:", "tel:")):
        return None
    try:
        resolved = urljoin(base, raw)
        parts = urlsplit(resolved)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    return resolved


def is_allowed_media_url(url: str | None) -> bool:
    """Return True only for HTTPS artwork URLs on the allowlisted hosts."""
    if not isinstance(url, str) or not url:
        return False
    try:
        parts = urlsplit(url.strip())
        hostname = (parts.hostname or "").lower()
    except ValueError:
        return False
    return (
        parts.scheme.lower() == "https"
        and hostname in ALLOWED_MEDIA_HOSTS
        and parts.port is None
        and parts.username is None
        and parts.password is None
    )


def media_proxy_url(url: str | None) -> str | None:
    """Return the local media-proxy URL for an allowlisted original image URL."""
    if not is_allowed_media_url(url):
        return None
    return "/media?u=" + quote(url.strip(), safe="")


def _absolute_http_url(url: str | None) -> str | None:
    if not isinstance(url, str):
        return None
    stripped = url.strip()
    if not stripped:
        return None
    try:
        parts = urlsplit(stripped)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    return stripped


def make_card(
    *,
    title: str,
    url: str | None,
    image_url: str | None,
    genre: str | None = None,
    rank: int | None = None,
    delta_text: str | None = None,
    meta_text: str | None = None,
    badge: str | None = None,
) -> dict | None:
    """Build a normalized card, dropping cards without a title or valid link."""
    clean_title = clean_text(title)
    clean_url = _absolute_http_url(url)
    if not clean_title or not clean_url:
        return None

    safe_image = image_url.strip() if is_allowed_media_url(image_url) else None
    return {
        "title": clean_title,
        "genre": clean_text(genre) or None,
        "url": clean_url,
        "image_url": safe_image,
        "thumb_url": media_proxy_url(safe_image),
        "rank": rank,
        "delta_text": clean_text(delta_text) or None,
        "meta_text": clean_text(meta_text) or None,
        "badge": clean_text(badge) or None,
    }
