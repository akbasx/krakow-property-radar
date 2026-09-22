"""Shared, local-only Telegram presentation helpers."""

from html import escape
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit


def listing_link(url: str) -> str:
    """Render a safe compact link without following or requesting the URL."""

    canonical = canonical_listing_url(url)
    if canonical is None:
        return "Listing link unavailable"
    return f'<a href="{escape(canonical, quote=True)}">🔎 View listing</a>'


def canonical_listing_url(url: str) -> str | None:
    """Conservatively remove local Otodom tracking wrappers and parameters."""

    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return None
    host = (parts.hostname or "").casefold()
    if host in {"otodom.pl", "www.otodom.pl"} and "/oferta/" in parts.path:
        return urlunsplit(("https", "www.otodom.pl", parts.path, "", ""))
    if host == "clicks.alerts.otodom.pl":
        query = parse_qs(parts.query)
        for target in query.get("url", []) + query.get("target", []):
            resolved = canonical_listing_url(unquote(target))
            if resolved is not None:
                return resolved
        return None
    if len(url) <= 512:
        return url
    return None
