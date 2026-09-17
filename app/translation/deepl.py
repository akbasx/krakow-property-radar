"""Official DeepL API implementation of the translation provider contract."""

from typing import Any

import httpx


class DeepLTranslationError(RuntimeError):
    """Raised for sanitized DeepL transport or response failures."""


class DeepLTranslationProvider:
    """Translate text through DeepL's documented HTTP API."""

    def __init__(
        self,
        api_key: str,
        *,
        api_url: str = "https://api-free.deepl.com",
        http_client: httpx.Client | None = None,
    ) -> None:
        self._api_key = api_key
        self._api_url = api_url.rstrip("/")
        self._http_client = http_client

    def translate(
        self,
        text: str,
        *,
        source_language: str = "PL",
        target_language: str = "TR",
    ) -> str:
        """Translate one title using the official `/v2/translate` endpoint."""

        try:
            if self._http_client is not None:
                response = self._request(self._http_client, text, source_language, target_language)
            else:
                with httpx.Client(timeout=15.0) as client:
                    response = self._request(client, text, source_language, target_language)
            response.raise_for_status()
            payload: Any = response.json()
            translated = payload["translations"][0]["text"]
            if not isinstance(translated, str) or not translated.strip():
                raise ValueError("empty translation")
            return translated.strip()
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as error:
            raise DeepLTranslationError("DeepL title translation failed.") from error

    def _request(
        self,
        client: httpx.Client,
        text: str,
        source_language: str,
        target_language: str,
    ) -> httpx.Response:
        return client.post(
            f"{self._api_url}/v2/translate",
            headers={"Authorization": f"DeepL-Auth-Key {self._api_key}"},
            data={
                "text": text,
                "source_lang": source_language,
                "target_lang": target_language,
            },
        )
