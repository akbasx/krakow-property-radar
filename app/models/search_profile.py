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
    minimum: int = Field(alias="min", gt=0, strict=True)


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
