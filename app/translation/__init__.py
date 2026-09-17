"""Optional title translation enrichment."""

from app.translation.base import TranslationProvider
from app.translation.deepl import DeepLTranslationProvider
from app.translation.factory import create_translation_provider
from app.translation.real_estate_glossary import (
    TRANSLATION_NORMALIZATION_VERSION,
    deterministic_glossary_title,
    protect_title,
    restore_title,
)
from app.translation.service import TitleTranslationService
from app.translation.settings import TranslationSettings

__all__ = [
    "DeepLTranslationProvider",
    "TitleTranslationService",
    "TranslationProvider",
    "TranslationSettings",
    "TRANSLATION_NORMALIZATION_VERSION",
    "create_translation_provider",
    "deterministic_glossary_title",
    "protect_title",
    "restore_title",
]
