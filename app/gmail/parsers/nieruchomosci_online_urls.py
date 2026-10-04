"""Locally evidenced Nieruchomosci Online offer URLs; no redirect resolution."""

import re
from urllib.parse import urljoin, urlsplit, urlunsplit

from app.models.property_listing import PropertyType

_HOST = re.compile(r"(?:[a-z0-9]+(?:-[a-z0-9]+)*\.)?nieruchomosci-online\.pl\Z")
_PATH = re.compile(r"/(?P<slug>[a-z0-9]+(?:[-,][a-z0-9]+)*)/(?P<id>[1-9][0-9]*)\.html\Z")


def canonical_nieruchomosci_url(href: str) -> str | None:
    """Accept only direct HTTPS property links observed in local snapshots/alerts."""

    if not href or re.search(r"[\x00-\x20\\]", href):
        return None
    try:
        if re.search(r"(?:^|/)\.{1,2}(?:/|$)", urlsplit(href).path):
            return None
        parsed = urlsplit(urljoin("https://www.nieruchomosci-online.pl", href))
        if (parsed.scheme != "https" or not _HOST.fullmatch(parsed.hostname or "")
                or parsed.username is not None or parsed.password is not None
                or ":" in parsed.netloc or parsed.port is not None
                or not _PATH.fullmatch(parsed.path)):
            return None
        url = urlunsplit(("https", parsed.hostname, parsed.path, "", ""))
        return url if nieruchomosci_property_type(url) is not None else None
    except ValueError:
        return None


def nieruchomosci_identity(url: str) -> str:
    """Preserve Gmail's numeric /<id>.html source identity, without fallbacks."""

    match = _PATH.fullmatch(urlsplit(url).path)
    if match is None:
        raise ValueError("No validated Nieruchomosci Online property identity")
    return match.group("id")


def nieruchomosci_property_type(url: str) -> PropertyType | None:
    match = _PATH.fullmatch(urlsplit(url).path)
    if match is None:
        return None
    tokens = match.group("slug").split(",")
    apartment = any(t == "nowe-mieszkanie" or t == "mieszkanie"
                    or t.startswith("mieszkanie-") for t in tokens)
    house = any(t == "dom" or t.startswith("dom-") for t in tokens)
    if apartment == house:
        return None
    return PropertyType.APARTMENT if apartment else PropertyType.HOUSE
