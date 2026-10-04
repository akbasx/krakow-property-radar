"""Parse user-saved Gratka apartment and house search HTML without web access.

Access/compliance: only manually supplied local snapshots; no downloads, link
following, browser automation, or bypass of website access restrictions.
"""

import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from app.inventory.models import InventorySeed
from app.inventory.saved_card_facts import seed_from_saved_card

_HOSTS = {"gratka.pl", "www.gratka.pl"}
_PATH = re.compile(
    r"/nieruchomosci/(?P<kind>mieszkanie|dom)-[a-z0-9-]+/(?P<token>ob|oi)/(?P<id>\d+)/?\Z",
    re.I,
)
_SECTION = "#pageListingProperty main .container-with-sidebar > section"
_CARD = 'a.property-card[data-cy="propertyUrl"]'


def canonical_gratka_url(href: str) -> str | None:
    """Validate the locally observed offer forms; trackers are never followed."""

    if not href or re.search(r"[\x00-\x20\\]", href):
        return None
    try:
        parsed = urlsplit(urljoin("https://gratka.pl", href))
        if (parsed.scheme not in {"http", "https"} or parsed.hostname not in _HOSTS
                or parsed.username is not None or parsed.password is not None
                or parsed.port is not None or not _PATH.fullmatch(parsed.path)):
            return None
    except ValueError:
        return None
    return urlunsplit((parsed.scheme, parsed.hostname, parsed.path.rstrip("/"), "", ""))


def gratka_identity(url: str) -> str:
    """Extract a numeric URL token for diagnostics, not seed eligibility."""

    match = _PATH.fullmatch(urlsplit(url).path)
    if match is None:
        raise ValueError("No validated Gratka offer identity")
    return match.group("id")


@dataclass(frozen=True, slots=True)
class GratkaHtmlParseResult:
    seeds: list[InventorySeed]
    cards_found: int
    duplicates: int
    failures: int
    failure_reasons: dict[str, int]
    failure_contexts: tuple[str, ...]
    encountered_identities: tuple[str, ...]
    promoted_cards: int


class GratkaHtmlSnapshotParser:
    def parse_file(self, path: str | Path, *, observed_at=None) -> GratkaHtmlParseResult:
        return self.parse_html(Path(path).read_text(encoding="utf-8-sig"),
                               observed_at=observed_at)

    def parse_html(self, html: str, *, observed_at=None) -> GratkaHtmlParseResult:
        soup = BeautifulSoup(html, "html.parser")
        sections = []
        for section in soup.select(_SECTION):
            heading = section.select_one("h1")
            breadcrumb = section.select_one(
                '.breadcrumb-wrapper a[href="/nieruchomosci/mieszkania"], '
                '.breadcrumb-wrapper a[href="/nieruchomosci/domy"]'
            )
            if heading and breadcrumb and re.search(
                r"\b(?:mieszkania|domy) na sprzedaż\b", heading.get_text(), re.I,
            ):
                sections.append(section)
        if len(sections) != 1:
            raise ValueError("Unrecognized or ambiguous Gratka results section")
        cards = [c for c in sections[0].select(_CARD)
                 if c.find_parent(attrs={"data-property-id": True}) is not None
                 and c.find_parent(["aside", "nav", "footer"]) is None]
        timestamp = observed_at or datetime.now(UTC)
        seeds = []
        seen = {}
        reasons: Counter[str] = Counter()
        contexts = []
        encountered = []
        failures = duplicates = promoted = 0
        for index, card in enumerate(cards, 1):
            promoted += "property-card--mega-highlighted" in card.get("class", [])
            url = canonical_gratka_url(str(card.get("href", "")))
            identity = gratka_identity(url) if url else None
            property_type = None
            unsupported_identity = False
            if url:
                encountered.append(identity)
                match = _PATH.fullmatch(urlsplit(url).path)
                unsupported_identity = match.group("token").casefold() != "ob"
                kind = match.group("kind").casefold()
                property_type = "house" if kind == "dom" else "apartment"
            try:
                if unsupported_identity:
                    # Valid URL, but /oi/ semantics and Gmail compatibility are unproven.
                    seed, errors = None, ("unsupported_gratka_offer_identity",)
                else:
                    seed, errors = seed_from_saved_card(
                        card, source="gratka", identity=identity, url=url,
                        property_type=property_type, timestamp=timestamp, check_title_rooms=True,
                    )
            except ValueError:
                seed, errors = None, ("invalid_listing_values",)
            if seed is not None and identity in seen:
                if seen[identity] != seed.listing.property_type:
                    seed, errors = None, ("identity_type_conflict",)
                else:
                    duplicates += 1
                    continue
            if seed is None:
                failures += 1
                reasons.update(errors)
                if len(contexts) < 20:
                    contexts.append(f"card {index} ({identity or 'no ID'}): {', '.join(errors)}")
            else:
                seen[identity] = seed.listing.property_type
                seeds.append(seed)
        return GratkaHtmlParseResult(seeds, len(cards), duplicates, failures, dict(reasons),
                                     tuple(contexts), tuple(encountered), promoted)
