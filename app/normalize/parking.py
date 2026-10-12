"""Derived parking affordability from existing facts; no fact or source writes."""

import re
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from functools import lru_cache

from app.models.property_listing import PropertyListing

_PARKING = re.compile(
    r"\b(?:gara[zż]\w*|garage|parking\w*|miejsc\w*\s+(?:postoj|parking)\w*)", re.I
)
_PUBLIC = re.compile(
    r"\b(?:publiczn\w*|og[oó]lnodost[eę]pn\w*|street|nearby|public|"
    r"przy\s+ulicy|na\s+ulicy|w\s+pobli[zż]u)\b", re.I
)
_MONEY = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:[ \u00a0.,]\d{3})+|\d+)"
    r"(?:[,.](\d{1,2}))?\s*(tys\.?|tysi[eę]cy)?\s*(?:z[łl](?:ot\w*)?|pln)\b", re.I
)
_MANDATORY = re.compile(r"\b(?:obowi[aą]zkow\w*|mandatory|required\s+purchase)\b", re.I)
_OPTIONAL = re.compile(r"\b(?:opcjonal\w*|optional|mo[zż]liwo[sś][cć]\s+zakupu)\b", re.I)
_EXTRA = re.compile(r"\b(?:dodatkowo\s+p[łl]atn\w*|dokup\w*|extra|additional)\b", re.I)
_OWNED = re.compile(
    r"\b(?:prywatn\w*|private|przynale[zż]\w*|w\s+cenie|included|"
    r"dodatkowo\s+p[łl]atn\w*)\b|"
    r"\b(?:zakup\w*|purchase)\s+(?:gara[zż]\w*|garage|miejsc\w*)\b", re.I
)
_QUOTE = re.compile(
    r"\bw\s+cenie\s+(?:promocyjn\w*\s+)?(?:za\s+)?\d|"
    r"(?:gara[zż]\w*|garage|parking|miejsc\w*\s+(?:postoj|parking)\w*)"
    r"\s*(?:[:=-]|cena|price|costs?|koszt)\s*\d", re.I
)
_INCLUDED_PROPERTY = re.compile(
    r"\bw\s+cenie\s+(?:mieszkania|lokalu|domu)|included\s+in\s+(?:the\s+)?price", re.I
)
_BOUNDARY = re.compile(r"[;!\n?]|(?<!\d)\.(?!\d)")
_RECURRING = re.compile(r"\b(?:wynaj\w*|najem|lease|rent|monthly|miesi[eę]czn\w*)\b", re.I)
_RENTAL_OFFER = re.compile(
    r"\b(?:wynaj\w*|najem|lease|rent)\s+(?:gara[zż]\w*|garage|miejsc\w*|parking)|"
    r"\b(?:gara[zż]\w*|garage|parking)\s+(?:do|na|for)\s+(?:wynaj\w*|rent|lease)", re.I
)


@dataclass(frozen=True, slots=True)
class ParkingAssessment:
    available: bool | None
    extra_pln: int
    mandatory: bool
    optional: bool
    cost_unknown: bool
    cautions: tuple[str, ...]

    def effective_price(self, listing: PropertyListing) -> int:
        """Buyer needs parking: quote the total if an optional space is selected."""
        return listing.price_pln + self.extra_pln


def assess_parking(listing: PropertyListing) -> ParkingAssessment:
    """Use bounded, parking-linked quotes, never unrelated prices or public parking."""
    return _assess_parking(
        listing.has_parking, listing.parking_description or "", listing.title,
        listing.description or "", listing.price_pln,
    )


@lru_cache(maxsize=256)
def _assess_parking(
    available: bool | None, field: str, title: str, description: str, price_pln: int
) -> ParkingAssessment:
    # Filter/opportunity/buyer/confidence use identical facts consecutively.
    # Immutable keys include price and all evidence; no mutable listing is cached.
    cautions = []
    if available is True and _PUBLIC.search(field):
        available = None
        cautions.append("Public/street parking does not confirm property parking")
    text = "\n".join((field, title, description))
    snippets = []
    for match in _PARKING.finditer(text):
        # Preserve decimal/thousands separators; stop at sentence/line boundaries.
        start, end = max(0, match.start() - 45), min(len(text), match.end() + 110)
        prefix = _BOUNDARY.split(re.sub(
            r"\btys\.", "tys", text[start:match.start()], flags=re.I
        ))[-1]
        suffix = _BOUNDARY.split(re.sub(
            r"\btys\.", "tys", text[match.end():end], flags=re.I
        ))[0]
        snippet = prefix + match.group(0) + suffix
        snippets.append(snippet)
    if (
        available is True
        and any(_PUBLIC.search(s) for s in snippets)
        and not any(_OWNED.search(s) for s in snippets)
    ):
        available = None
        cautions.append("Public/street parking does not confirm property parking")
    quotes = set()
    mandatory = optional = extra = recurring = False
    for snippet in snippets:
        if _INCLUDED_PROPERTY.search(snippet):
            continue
        required = bool(_MANDATORY.search(snippet))
        option = bool(_OPTIONAL.search(snippet))
        paid = bool(_EXTRA.search(snippet))
        quoted = bool(_QUOTE.search(snippet))
        rental = bool(_RENTAL_OFFER.search(snippet))
        # A quoted garage price (including the 1 PLN promotion) is a purchase
        # quote. "Parking included" without an amount adds no invented charge.
        money = [
            m for m in _MONEY.finditer(snippet)
            if not re.match(r"\s*/\s*m", snippet[m.end():], re.I)
        ]
        if not (required or option or paid or quoted or rental):
            continue
        mandatory |= required
        optional |= option
        extra |= paid or bool(money) or required or option or quoted or rental
        if rental or _RECURRING.search(snippet):
            recurring = True
            continue
        if len(money) == 1:
            m = money[0]
            value = Decimal(re.sub(r"[ \u00a0.,]", "", m[1]) + "." + (m[2] or "0"))
            amount = int((value * (1000 if m[3] else 1)).to_integral_value(ROUND_CEILING))
            quotes.add(amount)
    unknown = extra and (len(quotes) != 1 or recurring)
    amount = next(iter(quotes)) if len(quotes) == 1 and not recurring else 0
    if amount:
        kind = "Mandatory" if mandatory else "Optional" if optional else "Quoted"
        cautions.append(
            f"{kind} parking purchase: {amount:,} PLN extra; "
            f"total with parking {price_pln + amount:,} PLN"
        )
    if unknown:
        cautions.append("Additional parking cost is unverified; obtain a full quote")
    return ParkingAssessment(available, amount, mandatory, optional, unknown, tuple(cautions))
