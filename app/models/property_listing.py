"""Normalized property listing model shared by all source adapters."""

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from app.location_classification import canonical_city


class PropertyType(StrEnum):
    """Supported property categories."""

    APARTMENT = "apartment"
    HOUSE = "house"


class TransactionType(StrEnum):
    """Normalized property transaction categories."""

    SALE = "sale"
    RENT = "rent"


class MarketType(StrEnum):
    """Normalized real-estate market categories."""

    PRIMARY = "primary"
    SECONDARY = "secondary"
    UNKNOWN = "unknown"


class PropertyCondition(StrEnum):
    """Interior condition, separate from construction year and market type.

    DEVELOPER_STANDARD requires interior finishing, not move-in-ready condition.
    FULLY_RENOVATED also covers explicit move-in-ready evidence in the legacy model.
    NEW is a legacy explicit value, not inferred from recent construction alone.
    """

    NEW = "new"
    MODERN = "modern"
    FULLY_RENOVATED = "fully_renovated"
    NEEDS_RENOVATION = "needs_renovation"
    DEVELOPER_STANDARD = "developer_standard"
    UNKNOWN = "unknown"


class SellerType(StrEnum):
    """Normalized listing seller categories."""

    PRIVATE = "private"
    AGENCY = "agency"
    DEVELOPER = "developer"
    UNKNOWN = "unknown"


class PropertyListing(BaseModel):
    """Portal-independent representation of a property listing."""

    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1)
    source_listing_id: str = Field(min_length=1)
    url: str = Field(min_length=1)

    title: str = Field(min_length=1)
    transaction_type: TransactionType
    property_type: PropertyType
    market_type: MarketType
    price_pln: int = Field(gt=0, strict=True)
    area_m2: float = Field(gt=0, strict=True)
    rooms: int = Field(gt=0, strict=True)

    city: str = Field(min_length=1)
    district: str | None = None
    neighbourhood: str | None = None
    street: str | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)

    construction_year: int | None = Field(default=None, gt=0, strict=True)
    condition: PropertyCondition | None = None
    floor: int | None = Field(default=None, strict=True)
    total_floors: int | None = Field(default=None, gt=0, strict=True)
    elevator: bool | None = None

    has_parking: bool | None = None
    parking_description: str | None = None
    has_garden: bool | None = None
    garden_area_m2: float | None = Field(default=None, gt=0, strict=True)
    garden_legal_status: str | None = None
    has_balcony: bool | None = None
    has_terrace: bool | None = None

    description: str | None = None
    seller_type: SellerType | None = None
    published_at: datetime | None = None
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("city")
    @classmethod
    def normalize_city(cls, value: str) -> str:
        return canonical_city(value)

    @computed_field
    @property
    def price_per_m2_pln(self) -> float:
        """Return the listing price per square metre, rounded to grosz precision."""

        return round(self.price_pln / self.area_m2, 2)
