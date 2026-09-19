"""Deterministic Polish-to-Turkish real-estate title terminology."""

import re
from dataclasses import dataclass

TRANSLATION_NORMALIZATION_VERSION = 3


@dataclass(frozen=True, slots=True)
class ProtectedTitle:
    """Provider input plus the deterministic replacements it must retain."""

    text: str
    replacements: tuple[tuple[str, str], ...]


_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\b(\d+)\s*(?:m\.?\s*p\.?)(?!\w)", re.IGNORECASE),
        r"\1 park yeri",
    ),
    (re.compile(r"\bm\.?\s*p\.?(?!\w)", re.IGNORECASE), "park yeri"),
    (
        re.compile(
            r"\b(\d+)\s+(?:miejsca|miejsc)\s+"
            r"(?:postojowe|postojowych|parkingowe|parkingowych)\b",
            re.IGNORECASE,
        ),
        r"\1 park yeri",
    ),
    (
        re.compile(r"\b(\d+(?:[.,]\d+)?)\s*m(?:2|²)\s+ogrodu\b", re.IGNORECASE),
        r"\1 m² bahçe",
    ),
    (re.compile(r"\b(\d+)\s+poko(?:i|je)\b", re.IGNORECASE), r"\1 oda"),
    (
        re.compile(r"\b(\d+)\s*min\.?\s+od\s+centrum\b", re.IGNORECASE),
        r"Merkeze \1 dk",
    ),
    (re.compile(r"\b(\d+)\s*km\s+od\s+Krakowa\b", re.IGNORECASE), r"Krakow'a \1 km"),
    (re.compile(r"\bgaraż\s+podziemny\b", re.IGNORECASE), "yer altı garajı"),
    (
        re.compile(r"\bpoddasze\s+do\s+adaptacji\b", re.IGNORECASE),
        "dönüşüme uygun çatı katı",
    ),
    (
        re.compile(r"\bstan\s+surowy\s+zamkni(?:e|ę|\?)ty\b", re.IGNORECASE),
        "kapalı kaba inşaat",
    ),
    (re.compile(r"\bstan\s+surowy\s+otwarty\b", re.IGNORECASE), "açık kaba inşaat"),
    (re.compile(r"\bstan\s+surowy\b", re.IGNORECASE), "kaba inşaat"),
    (re.compile(r"\bdo\s+adaptacji\b", re.IGNORECASE), "uyarlama gerekli"),
    (re.compile(r"\bkomórka\s+lokatorska\b", re.IGNORECASE), "depo alanı"),
    (re.compile(r"\bstan\s+deweloperski\b", re.IGNORECASE), "geliştirici teslim durumu"),
    (re.compile(r"\brynek\s+pierwotny\b", re.IGNORECASE), "birincil piyasa"),
    (re.compile(r"\brynek\s+wtórny\b", re.IGNORECASE), "ikinci el piyasa"),
    (re.compile(r"\b(?:bez|brak)\s+PCC\b", re.IGNORECASE), "PCC vergisi yok"),
    (re.compile(r"\bbez\s+podatku\s+PCC\b", re.IGNORECASE), "PCC vergisi yok"),
    (re.compile(r"\b0\s*%\s+prowizji\b", re.IGNORECASE), "komisyonsuz"),
    (re.compile(r"\bbez\s+prowizji\b", re.IGNORECASE), "komisyonsuz"),
    (re.compile(r"\bdo\s+remontu\b", re.IGNORECASE), "tadilat gerekli"),
    (re.compile(r"\bpo\s+remoncie\b", re.IGNORECASE), "yenilenmiş"),
    (re.compile(r"\bz\s+ogrodem\b", re.IGNORECASE), "Bahçeli"),
    (re.compile(r"\bdwupoziomowe\b", re.IGNORECASE), "Dubleks"),
    (re.compile(r"\bmiejsce\s+(?:postojowe|parkingowe)\b", re.IGNORECASE), "park yeri"),
    (re.compile(r"\bmiejsca\s+(?:postojowe|parkingowe)\b", re.IGNORECASE), "park yerleri"),
    (re.compile(r"\bgaraż\b", re.IGNORECASE), "garaj"),
    (re.compile(r"\bogródek\b|\bogród\b", re.IGNORECASE), "bahçe"),
    (re.compile(r"\bbalkon\b", re.IGNORECASE), "balkon"),
    (re.compile(r"\btaras\b", re.IGNORECASE), "teras"),
    (re.compile(r"\bparter\b", re.IGNORECASE), "zemin kat"),
    (re.compile(r"\bpiętro\b", re.IGNORECASE), "kat"),
    (re.compile(r"\bwinda\b", re.IGNORECASE), "asansör"),
)


def protect_title(title: str) -> ProtectedTitle:
    """Replace recognized phrases with collision-safe provider placeholders."""

    text = title
    replacements: list[tuple[str, str]] = []
    for pattern, replacement in _RULES:

        def replace(match: re.Match[str], replacement: str = replacement) -> str:
            translated = match.expand(replacement)
            placeholder = f"__KPR_GLOSSARY_{len(replacements):03d}__"
            while placeholder in title:
                placeholder = f"_{placeholder}_"
            replacements.append((placeholder, translated))
            return placeholder

        text = pattern.sub(replace, text)
    return ProtectedTitle(text, tuple(replacements))


def restore_title(provider_output: str, protected: ProtectedTitle) -> str:
    """Restore all protected terms, failing closed if a provider altered a token."""

    restored = provider_output
    for placeholder, translated in protected.replacements:
        if placeholder not in restored:
            return deterministic_glossary_title_from_protected(protected)
        restored = restored.replace(placeholder, translated)
    return restored.strip()


def deterministic_glossary_title(title: str) -> str:
    """Apply only known glossary replacements, without network translation."""

    protected = protect_title(title)
    return deterministic_glossary_title_from_protected(protected)


def deterministic_glossary_title_from_protected(protected: ProtectedTitle) -> str:
    restored = protected.text
    for placeholder, translated in protected.replacements:
        restored = restored.replace(placeholder, translated)
    return restored.strip()
