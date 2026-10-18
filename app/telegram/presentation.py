"""Shared, local-only Telegram presentation helpers."""

import re
from dataclasses import dataclass
from html import escape, unescape
from urllib.parse import parse_qsl, unquote, urlsplit, urlunsplit

from app.analytics import EvidenceQuality, ListingMarketContext
from app.models.property_listing import PropertyCondition

MAX_TRACKING_WRAPPER_DEPTH = 3
MAX_PERCENT_DECODE_ROUNDS = 3
_OTODOM_HOSTS = {"otodom.pl", "www.otodom.pl"}
_OTODOM_TRACKER_HOST = "clicks.alerts.otodom.pl"
_OTODOM_OFFER_PATH = re.compile(
    r"/(?:pl/)?oferta/[^/\x00-\x20?#]+-ID[A-Za-z0-9]+(?:\.html)?\Z"
)
_TARGET_PARAMETERS = {"url", "target", "redirect"}

_SOURCE_LABELS = {
    "otodom": "Otodom",
    "olx": "OLX",
    "morizon": "Morizon",
    "gratka": "Gratka",
    "nieruchomosci online": "Nieruchomosci Online",
    "domiporta": "Domiporta",
    "mock": "Mock",
}


def source_label(source: str) -> str:
    """Display a source without changing its stored or matching identity.

    Return plain text; HTML renderers must escape it at their output boundary.
    """

    readable = " ".join(source.replace("_", " ").replace("-", " ").split())
    return _SOURCE_LABELS.get(readable.casefold(), readable.title() or "Unknown")


def condition_label(condition: PropertyCondition | str | None) -> str:
    """Describe interior condition without implying that developer finish is habitable."""

    return {
        "developer_standard": "Developer standard (interior finishing required)",
        "fully_renovated": "Renovated / move-in ready",
        "needs_renovation": "Needs renovation",
        "modern": "Modern",
        "new": "New (interior finish unverified)",
        "unknown": "Unknown",
        None: "Unknown",
    }.get(condition, str(condition).replace("_", " ").title())


def buyer_criteria_facts(listing) -> list[str]:
    """Compact explicit secondary evidence; unknown optional fields are omitted."""
    facts = []
    if listing.admin_fee_pln_month is not None:
        facts.append(f"💸 Czynsz {listing.admin_fee_pln_month:g} PLN")
    floor = f"🏢 Floor {listing.floor}" if listing.floor is not None else ""
    if floor and listing.total_floors is not None:
        floor += f"/{listing.total_floors}"
    elevator = {True: "🛗 Elevator ✅", False: "🛗 Elevator ❌", None: ""}[listing.elevator]
    if floor or elevator:
        facts.append(" · ".join(part for part in (floor, elevator) if part))
    for mode, label in (("tram", "🚋 Tram"), ("rail", "🚆 Rail"), ("bus", "🚌 Bus")):
        meters = getattr(listing, f"{mode}_meters")
        minutes = getattr(listing, f"{mode}_minutes")
        if meters is not None or minutes is not None:
            distance = f"{meters} m" if meters is not None else f"{minutes} min"
            facts.append(f"{label} {distance}")
            break
    ownership = {
        "full_ownership": "Full ownership", "cooperative_ownership": "Cooperative ownership",
        "land_register_stated": "KW stated", "requires_review": "Legal form: review",
        "other": "Other stated legal form",
    }.get(listing.ownership_type)
    if ownership:
        facts.append(f"📜 {ownership}")
    if listing.building_condition and listing.building_condition != "unknown":
        facts.append("🔧 Building " + listing.building_condition.replace("_", " "))
    return facts


def compact_market_context_lines(context: ListingMarketContext | None) -> list[str]:
    """Render coverage-aware context without changing the analytical evidence."""

    if context is None:
        return []
    if context.evidence_quality is EvidenceQuality.LOW:
        return [
            "📊 MARKET",
            "Market context: insufficient local evidence",
            "Evidence: Low",
            context.caveat,
        ]
    relation = "below" if context.delta_percent < 0 else "above"
    return [
        "📊 MARKET",
        f"{context.listing_price_per_m2:,.0f} PLN/m²",
        f"Area median: {context.benchmark_median_price_per_m2:,.0f} PLN/m²",
        f"≈ {abs(context.delta_percent):.1f}% {relation} known inventory",
        f"Evidence: {context.evidence_quality.value.title()}",
        context.caveat,
    ]


@dataclass(frozen=True, slots=True)
class LinkResolution:
    """Safe local link result with a compact audit explanation."""

    canonical_url: str | None
    method: str
    reason: str | None = None


def listing_link(url: str) -> str:
    """Render a safe compact link without following or requesting the URL."""

    resolution = resolve_listing_url(url)
    if resolution.canonical_url is None:
        return "Listing link unavailable"
    return (
        f'<a href="{escape(resolution.canonical_url, quote=True)}">'
        "🔎 View listing</a>"
    )


def canonical_listing_url(url: str) -> str | None:
    """Return a validated canonical URL, without making a request."""

    return resolve_listing_url(url).canonical_url


def resolve_listing_url(url: str) -> LinkResolution:
    """Resolve only destinations proven by the supplied local URL evidence."""

    return _resolve_url(unescape(url).strip(), wrapper_depth=0, require_otodom=False)


def _resolve_url(
    url: str, *, wrapper_depth: int, require_otodom: bool
) -> LinkResolution:
    if not url or any(character in url for character in "\r\n\t"):
        return LinkResolution(None, "unavailable", "empty or malformed URL")
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").casefold()
        port = parts.port
    except ValueError:
        return LinkResolution(None, "unavailable", "malformed URL authority")
    if parts.scheme.casefold() not in {"http", "https"} or not host:
        return LinkResolution(None, "unavailable", "URL is not HTTP(S)")
    if parts.username is not None or parts.password is not None:
        return LinkResolution(None, "unavailable", "credential-bearing URL rejected")

    if host in _OTODOM_HOSTS:
        if port not in {None, 80, 443}:
            return LinkResolution(None, "unavailable", "nonstandard Otodom port rejected")
        if not _OTODOM_OFFER_PATH.fullmatch(parts.path):
            return LinkResolution(None, "unavailable", "Otodom offer path or listing ID is missing")
        if "%2f" in parts.path.casefold() or "%5c" in parts.path.casefold():
            return LinkResolution(None, "unavailable", "encoded path separator rejected")
        canonical = urlunsplit(("https", "www.otodom.pl", parts.path, "", ""))
        return LinkResolution(canonical, "canonical_otodom", None)

    if host == _OTODOM_TRACKER_HOST:
        if wrapper_depth >= MAX_TRACKING_WRAPPER_DEPTH:
            return LinkResolution(None, "unavailable", "tracking wrapper depth exceeded")
        if port not in {None, 80, 443}:
            return LinkResolution(None, "unavailable", "nonstandard tracker port rejected")
        try:
            query = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=40)
        except ValueError:
            return LinkResolution(None, "unavailable", "malformed tracking query")
        targets = [
            (key.casefold(), value)
            for key, value in query
            if key.casefold() in _TARGET_PARAMETERS
        ]
        if not targets:
            return LinkResolution(
                None,
                "opaque_tracking_url",
                "tracker path has no locally embedded Otodom offer URL",
            )
        resolutions = [
            (key, _resolve_embedded_target(value, wrapper_depth + 1))
            for key, value in targets
            if value.strip()
        ]
        if len(resolutions) != len(targets) or not resolutions:
            return LinkResolution(None, "unavailable", "tracking target is empty")
        if any(resolution.canonical_url is None for _, resolution in resolutions):
            return LinkResolution(
                None, "unavailable", "embedded target is not a proven Otodom offer"
            )
        canonical_urls = {resolution.canonical_url for _, resolution in resolutions}
        if len(canonical_urls) != 1:
            return LinkResolution(None, "unavailable", "tracking URL contains ambiguous targets")
        key, resolution = resolutions[0]
        return LinkResolution(
            resolution.canonical_url,
            f"embedded_{key}:{resolution.method}",
            None,
        )

    if "otodom.pl" in host:
        return LinkResolution(None, "unavailable", "unrecognized Otodom hostname")
    if require_otodom:
        return LinkResolution(None, "unavailable", "embedded target host is not Otodom")
    if len(url) <= 512:
        return LinkResolution(url, "direct_external", None)
    return LinkResolution(None, "unavailable", "URL exceeds safe display length")


def _resolve_embedded_target(value: str, wrapper_depth: int) -> LinkResolution:
    candidate = unescape(value).strip()
    for decode_round in range(MAX_PERCENT_DECODE_ROUNDS + 1):
        resolution = _resolve_url(
            candidate,
            wrapper_depth=wrapper_depth,
            require_otodom=True,
        )
        if resolution.canonical_url is not None:
            return resolution
        if decode_round == MAX_PERCENT_DECODE_ROUNDS:
            break
        decoded = unquote(candidate)
        if decoded == candidate:
            break
        candidate = decoded
    return LinkResolution(None, "unavailable", "embedded target did not resolve within safe bounds")
