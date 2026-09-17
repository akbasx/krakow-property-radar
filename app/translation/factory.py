"""Construct an optional configured translation provider."""

import logging

from app.translation.base import TranslationProvider
from app.translation.deepl import DeepLTranslationProvider
from app.translation.settings import TranslationSettings

LOGGER = logging.getLogger(__name__)


def create_translation_provider(
    settings: TranslationSettings,
) -> TranslationProvider | None:
    """Build a provider or disable enrichment without blocking the application."""

    if settings.provider is None:
        return None
    if settings.provider != "deepl":
        LOGGER.warning("Unknown translation provider; title translation is disabled.")
        return None
    if settings.api_key is None:
        LOGGER.warning("DEEPL_API_KEY is unavailable; title translation is disabled.")
        return None
    return DeepLTranslationProvider(settings.api_key, api_url=settings.api_url)
