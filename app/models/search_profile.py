"""Validated models for YAML-based property search profiles."""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.property_listing import (
    MarketType,
    PropertyCondition,
    PropertyType,
    TransactionType,
)


class StrictModel(BaseModel):
    """Base model that rejects unknown configuration keys."""

    model_config = ConfigDict(extra="forbid")


class TransactionConfig(StrictModel):
    type: TransactionType


class LocationConfig(StrictModel):
    city: str = Field(min_length=1)
    outside_city_allowed: bool = Field(strict=True)
    radius_km: float | None = Field(default=None, gt=0, strict=True)

    @model_validator(mode="after")
    def validate_radius_relevance(self) -> LocationConfig:
        if self.outside_city_allowed and self.radius_km is None:
            message = "location.radius_km is required when outside-city listings are allowed"
            raise ValueError(message)
        if not self.outside_city_allowed and self.radius_km is not None:
            message = "location.radius_km is only valid when outside-city listings are allowed"
            raise ValueError(message)
        return self


class PriceConfig(StrictModel):
    preferred_min_pln: int = Field(gt=0, strict=True)
    hard_max_pln: int = Field(gt=0, strict=True)

    @model_validator(mode="after")
    def validate_range(self) -> PriceConfig:
        if self.preferred_min_pln > self.hard_max_pln:
            raise ValueError("price.preferred_min_pln cannot exceed price.hard_max_pln")
        return self


class AreaConfig(StrictModel):
    min_m2: float = Field(gt=0, strict=True)


class RoomsConfig(StrictModel):
    unrestricted: bool = Field(strict=True)
    minimum: int | None = Field(default=None, alias="min", gt=0, strict=True)

    @model_validator(mode="after")
    def validate_restriction(self) -> RoomsConfig:
        if self.unrestricted and self.minimum is not None:
            raise ValueError("rooms.min must be omitted when rooms are unrestricted")
        if not self.unrestricted and self.minimum is None:
            raise ValueError("rooms.min is required when rooms are restricted")
        return self


class OutsideCityConfig(StrictModel):
    requires_value_advantage: bool = Field(strict=True)


class RequirementConfig(StrictModel):
    required: bool = Field(strict=True)


class PreferenceConfig(StrictModel):
    required: bool = Field(strict=True)
    preferred: bool = Field(strict=True)


class ConstructionConfig(StrictModel):
    preferred_min_year: int = Field(gt=0, strict=True)


class ConditionConfig(StrictModel):
    accepted: list[PropertyCondition] = Field(min_length=1)


class SearchProfile(StrictModel):
    """One validated set of property search criteria."""

    name: str = Field(min_length=1)
    transaction: TransactionConfig
    location: LocationConfig
    outside_city: OutsideCityConfig
    preferred_areas: list[str] = Field(default_factory=list)
    preferred_region_description: list[str] = Field(default_factory=list)
    price: PriceConfig
    area: AreaConfig
    rooms: RoomsConfig
    property_types: list[PropertyType] = Field(min_length=1)
    market_types: list[MarketType] = Field(min_length=1)
    parking: RequirementConfig
    garden: PreferenceConfig
    construction: ConstructionConfig
    condition: ConditionConfig
