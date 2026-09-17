"""Replaceable translation provider contract."""

from typing import Protocol


class TranslationProvider(Protocol):
    """Translate text without imposing a specific external API."""

    def translate(
        self,
        text: str,
        *,
        source_language: str = "PL",
        target_language: str = "TR",
    ) -> str:
        """Return translated text or raise a provider-specific failure."""
        ...
