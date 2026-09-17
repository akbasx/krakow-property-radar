"""Preview deterministic real-estate glossary handling without network access."""

import argparse
from collections.abc import Sequence

from app.translation.real_estate_glossary import deterministic_glossary_title, protect_title


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("title")
    arguments = parser.parse_args(argv)
    protected = protect_title(arguments.title)
    print(f"Original: {arguments.title}")
    print(f"Protected: {protected.text}")
    print(f"Glossary preview: {deterministic_glossary_title(arguments.title)}")
    print("Network translation: NOT PERFORMED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
