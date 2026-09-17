"""Cache-aware, failure-tolerant title translation orchestration."""

import logging
from typing import Protocol

from app.models.property_listing import PropertyListing
from app.translation.base import TranslationProvider
from app.translation.real_estate_glossary import protect_title, restore_title

LOGGER = logging.getLogger(__name__)


class TranslationCache(Protocol):
    """Minimal persistence contract needed by translation enrichment."""

    def get_title_translation(
        self, source: str, source_listing_id: str, original_title: str
    ) -> str | None: ...

    def save_title_translation(
        self,
        source: str,
        source_listing_id: str,
        original_title: str,
        translated_title_tr: str,
    ) -> None: ...


class TitleTranslationService:
    """Reuse exact-title cache entries and degrade safely on provider failures."""

    def __init__(
        self,
        cache: TranslationCache,
        provider: TranslationProvider | None = None,
    ) -> None:
        self._cache = cache
        self._provider = provider

    def get_or_translate(self, listing: PropertyListing) -> str | None:
        """Return cached/translated Turkish title without affecting core processing."""

        cached = self._cache.get_title_translation(
            listing.source, listing.source_listing_id, listing.title
        )
        if cached is not None or self._provider is None:
            return cached
        try:
            protected = protect_title(listing.title)
            provider_output = self._provider.translate(
                protected.text, source_language="PL", target_language="TR"
            )
            translated = restore_title(provider_output, protected)
            self._cache.save_title_translation(
                listing.source,
                listing.source_listing_id,
                listing.title,
                translated,
            )
            return translated
        except Exception as error:
            LOGGER.warning("Title translation unavailable (%s).", type(error).__name__)
            return None
