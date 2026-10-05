"""Street extraction confined to source fields and corroborated location names."""

import re

STREET_PATTERN = re.compile(r"\b(?:ul\.|ulica)\s+[^|,\d\r\n]+", re.IGNORECASE)
_PREFIX = re.compile(r"\b(?:ul\.|ulica)\s+", re.IGNORECASE)


def street_from_field(text: str) -> str | None:
    """Preserve legacy street spelling within one source field, never across fields."""

    match = STREET_PATTERN.search(text)
    return match[0].strip() if match else None


def corroborated_street(text: str, location: str) -> str | None:
    """Bound explicit street text by a name also present in the location field.

    Result-card locations may use a full patron name while the snippet uses its
    surname. Accept only an exact component or its whole-word suffix, preserving
    the observed spelling. No guessed street/district ordering or marketing-word
    blacklist is needed. Ambiguous multiple street names are left to the caller.
    """

    names = set()
    for component in location.split(","):
        words = _PREFIX.sub("", " ".join(component.split())).split()
        names.update(" ".join(words[index:]) for index in range(len(words)))
    matches = set()
    for prefix in _PREFIX.finditer(text):
        tail = text[prefix.end():]
        for name in sorted(names, key=len, reverse=True):
            match = re.match(re.escape(name) + r"(?=$|[\s.,;:|()\-–—])", tail, re.I)
            if match:
                matches.add(text[prefix.start():prefix.end() + match.end()].strip())
                break
    return next(iter(matches)) if len(matches) == 1 else None
