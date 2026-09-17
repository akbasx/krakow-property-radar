"""Tests for search profile validation and YAML loading."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config_loader import SearchProfileConfigError, load_search_profile
from app.models.search_profile import SearchProfile

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REAL_PROFILE_PATH = PROJECT_ROOT / "config" / "search_profile.yaml"


def valid_profile_data() -> dict[str, object]:
    return {
        "name": "test_profile",
        "transaction": {"type": "sale"},
        "location": {
            "city": "Kraków",
            "outside_city_allowed": True,
            "radius_km": 15.0,
        },
        "outside_city": {"requires_value_advantage": True},
        "preferred_areas": [],
        "preferred_region_description": [],
        "price": {"preferred_min_pln": 500_000, "hard_max_pln": 900_000},
        "area": {"min_m2": 60.0},
        "rooms": {"unrestricted": True},
        "property_types": ["apartment", "house"],
        "market_types": ["primary", "secondary"],
        "parking": {"required": True},
        "garden": {"required": False, "preferred": True},
        "construction": {"preferred_min_year": 2015},
        "condition": {"accepted": ["new", "modern", "fully_renovated"]},
    }


def test_real_search_profile_loads() -> None:
    profile = load_search_profile(REAL_PROFILE_PATH)

    assert profile.name == "krakow_home_search"
    assert profile.location.city == "Kraków"
    assert profile.parking.required is True
    assert profile.location.outside_city_allowed is True
    assert profile.location.radius_km == 15
    assert profile.rooms.unrestricted is True
    assert profile.rooms.minimum is None
    assert profile.outside_city.requires_value_advantage is True
    assert profile.price.hard_max_pln == 900_000
    assert profile.construction.preferred_min_year == 2015
    assert profile.garden.preferred is True
    assert profile.garden.required is False


def test_price_minimum_cannot_exceed_maximum() -> None:
    data = valid_profile_data()
    data["price"] = {"preferred_min_pln": 900_001, "hard_max_pln": 900_000}

    with pytest.raises(ValidationError, match="cannot exceed"):
        SearchProfile.model_validate(data)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("area", {"min_m2": 0.0}),
        ("rooms", {"unrestricted": False, "min": 0}),
    ],
)
def test_positive_minimums_are_required(field: str, value: object) -> None:
    data = valid_profile_data()
    data[field] = value

    with pytest.raises(ValidationError):
        SearchProfile.model_validate(data)


@pytest.mark.parametrize("radius", [0.0, -1.0])
def test_radius_must_be_positive(radius: float) -> None:
    data = valid_profile_data()
    data["location"] = {
        "city": "Kraków",
        "outside_city_allowed": True,
        "radius_km": radius,
    }

    with pytest.raises(ValidationError):
        SearchProfile.model_validate(data)


def test_radius_is_required_only_when_outside_city_is_allowed() -> None:
    data = valid_profile_data()
    data["location"] = {"city": "Kraków", "outside_city_allowed": True}

    with pytest.raises(ValidationError, match="radius_km is required"):
        SearchProfile.model_validate(data)

    data["location"] = {
        "city": "Kraków",
        "outside_city_allowed": False,
        "radius_km": 15.0,
    }
    with pytest.raises(ValidationError, match="only valid"):
        SearchProfile.model_validate(data)


def test_future_profile_can_restrict_rooms() -> None:
    data = valid_profile_data()
    data["rooms"] = {"unrestricted": False, "min": 3}

    profile = SearchProfile.model_validate(data)

    assert profile.rooms.minimum == 3


def test_missing_config_file_has_clear_error(tmp_path: Path) -> None:
    missing_path = tmp_path / "missing.yaml"

    with pytest.raises(SearchProfileConfigError, match="not found"):
        load_search_profile(missing_path)


def test_malformed_yaml_has_clear_error(tmp_path: Path) -> None:
    config_path = tmp_path / "malformed.yaml"
    config_path.write_text("price: [unclosed", encoding="utf-8")

    with pytest.raises(SearchProfileConfigError, match="Malformed YAML"):
        load_search_profile(config_path)


def test_invalid_yaml_values_raise_validation_error(tmp_path: Path) -> None:
    config_path = tmp_path / "invalid.yaml"
    config_path.write_text("name: invalid\nunexpected: true\n", encoding="utf-8")

    with pytest.raises(ValidationError):
        load_search_profile(config_path)
