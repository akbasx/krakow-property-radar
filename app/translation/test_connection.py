"""Explicit one-request DeepL connectivity diagnostic."""

from app.translation import TranslationSettings, create_translation_provider

SOURCE_TEXT = "Mieszkanie z balkonem i miejscem parkingowym"


def main() -> int:
    """Translate one fixed title without exposing credentials or request details."""

    translated = "<unavailable>"
    status = "FAILURE"
    try:
        settings = TranslationSettings.from_environment()
        provider = create_translation_provider(settings)
        if provider is not None:
            translated = provider.translate(
                SOURCE_TEXT,
                source_language="PL",
                target_language="TR",
            )
            status = "SUCCESS"
    except Exception:
        pass

    print(f"Source text: {SOURCE_TEXT}")
    print(f"Translated text: {translated}")
    print(f"Status: {status}")
    return 0 if status == "SUCCESS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
