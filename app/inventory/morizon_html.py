"""Parse manually saved Morizon apartment/house results, never request a website.

Access/compliance: caller-provided browser snapshots only; no downloads, redirects,
browser automation, or bypass of access restrictions. DOM verified on local snapshots.
"""

import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from app.inventory.models import InventorySeed
from app.inventory.saved_card_facts import seed_from_saved_card

_HOSTS = {"morizon.pl", "www.morizon.pl"}
_PATH = re.compile(r"/oferta/sprzedaz-(?P<kind>mieszkanie|dom)-[a-z0-9-]+(?:\.html)?\Z", re.I)
_ID = re.compile(r"-mzn(\d+)(?:\.html)?\Z", re.I)
_RESULT_SECTION = "#pageListingProperty main .container-with-sidebar > section"
_CARD = 'a.property-card[data-cy="propertyUrl"]'


def canonical_morizon_url(href: str) -> str | None:
    """Validate a locally evidenced apartment/house offer; never resolve a redirect."""

    if not href or re.search(r"[\x00-\x20\\]", href):
        return None
    try:
        parsed = urlsplit(urljoin("https://www.morizon.pl", href))
        if (parsed.scheme not in {"http", "https"} or parsed.hostname not in _HOSTS
                or parsed.username is not None or parsed.password is not None
                or parsed.port is not None or not _PATH.fullmatch(parsed.path)):
            return None
    except ValueError:
        return None
    return urlunsplit((parsed.scheme, parsed.hostname, parsed.path, "", ""))


def morizon_identity(url: str) -> str:
    """Match Gmail's mzn identity; only a validated offer URL may supply fallback."""

    match = _ID.search(urlsplit(url).path)
    return f"mzn{match.group(1)}" if match else (
        "url-" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    )


@dataclass(frozen=True, slots=True)
class MorizonHtmlParseResult:
    seeds: list[InventorySeed]
    cards_found: int
    duplicates: int
    failures: int
    failure_reasons: dict[str, int]
    failure_contexts: tuple[str, ...] = ()
    encountered_identities: tuple[str, ...] = ()


class MorizonHtmlSnapshotParser:
    """Use the real result-section/card markers, for normal and promoted cards."""

    def parse_file(self, path: str | Path, *, observed_at=None) -> MorizonHtmlParseResult:
        return self.parse_html(Path(path).read_text(encoding="utf-8-sig"),
                               observed_at=observed_at)

    def parse_html(self, html: str, *, observed_at=None) -> MorizonHtmlParseResult:
        soup = BeautifulSoup(html, "html.parser")
        sections = [s for s in soup.select(_RESULT_SECTION)
                    if s.select_one(".listing__pagination") is not None
                    or _single_page_house_search(s)]
        # Multiple result regions are not safely attributable to the main search.
        if len(sections) != 1:
            raise ValueError("Unrecognized or ambiguous Morizon result section")
        cards = [c for c in sections[0].select(_CARD)
                 if c.find_parent(attrs={"data-property-id": True}) is not None
                 and c.find_parent(["aside", "nav", "footer"]) is None]
        timestamp = observed_at or datetime.now(UTC)
        seeds = []
        seen = {}
        failures = duplicates = 0
        reasons: Counter[str] = Counter()
        contexts = []
        encountered = []
        for index, card in enumerate(cards, 1):
            if raw_url := canonical_morizon_url(str(card.get("href", ""))):
                encountered.append(morizon_identity(raw_url))
            try:
                seed, errors = _parse_card(card, timestamp)
            except ValueError:
                seed, errors = None, ("invalid_listing_values",)
            if seed is None:
                failures += 1
                reasons.update(errors)
                if len(contexts) < 20:
                    contexts.append(f"card {index}: {', '.join(errors)}")
            elif seed.listing.source_listing_id in seen:
                if seen[seed.listing.source_listing_id] != seed.listing.property_type:
                    failures += 1
                    reasons["identity_type_conflict"] += 1
                    contexts.append(f"card {index}: identity_type_conflict")
                else:
                    duplicates += 1
            else:
                seen[seed.listing.source_listing_id] = seed.listing.property_type
                seeds.append(seed)
        return MorizonHtmlParseResult(seeds, len(cards), duplicates, failures,
                                      dict(reasons), tuple(contexts), tuple(encountered))




def _single_page_house_search(section: Tag) -> bool:
    """The observed one-page house search has no pagination; require both markers."""

    heading = section.select_one("h1")
    return bool(heading and re.search(r"\bdomy na sprzedaż\b", heading.get_text(), re.I)
                and section.select_one('.breadcrumb-wrapper a[href="/domy/"]'))


def _parse_card(card: Tag, timestamp: datetime) -> tuple[InventorySeed | None, tuple[str, ...]]:
    url = canonical_morizon_url(str(card.get("href", "")))
    identity = morizon_identity(url) if url else None
    property_type = None
    if url:
        kind = _PATH.fullmatch(urlsplit(url).path).group("kind").casefold()
        property_type = "house" if kind == "dom" else "apartment"
    return seed_from_saved_card(
        card, source="morizon", identity=identity, url=url,
        property_type=property_type, timestamp=timestamp,
    )
