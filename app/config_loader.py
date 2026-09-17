"""Load and validate application search configuration."""

from pathlib import Path
from typing import Any

import yaml

from app.models.search_profile import SearchProfile


class SearchProfileConfigError(ValueError):
    """Raised when a search profile file cannot be read as YAML."""


def load_search_profile(path: str | Path) -> SearchProfile:
    """Load one search profile from YAML and validate its complete structure."""

    config_path = Path(path)
    try:
        raw_config: Any = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise SearchProfileConfigError(f"Search profile file not found: {config_path}") from error
    except (OSError, UnicodeError) as error:
        raise SearchProfileConfigError(f"Unable to read search profile: {config_path}") from error
    except yaml.YAMLError as error:
        message = f"Malformed YAML in search profile: {config_path}"
        raise SearchProfileConfigError(message) from error

    return SearchProfile.model_validate(raw_config)
