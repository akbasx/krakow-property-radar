"""Optional translation settings loaded without requiring credentials."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

from dotenv import load_dotenv


@dataclass(frozen=True, slots=True)
class TranslationSettings:
    """Configuration for an optional official translation provider."""

    provider: str | None
    api_key: str | None
    api_url: str = "https://api-free.deepl.com"

    @classmethod
    def from_environment(
        cls,
        *,
        environment: Mapping[str, str] | None = None,
        load_env_file: bool = True,
    ) -> TranslationSettings:
        """Return disabled settings when provider configuration is absent."""

        if environment is None:
            if load_env_file:
                load_dotenv(override=False)
            environment = os.environ
        provider = environment.get("TRANSLATION_PROVIDER", "").strip().casefold() or None
        api_key = environment.get("DEEPL_API_KEY", "").strip() or None
        api_url = (
            environment.get("DEEPL_API_URL", "").strip()
            or "https://api-free.deepl.com"
        )
        return cls(provider=provider, api_key=api_key, api_url=api_url.rstrip("/"))
