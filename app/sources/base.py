"""Source adapter boundary for normalized property listings."""

from abc import ABC, abstractmethod

from app.models.property_listing import PropertyListing


class SourceAdapter(ABC):
    """Interface implemented independently by every listing source."""

    @property
    @abstractmethod
    def source_name(self) -> str:
        """Return the stable normalized name of this source."""

    @abstractmethod
    def fetch_listings(self) -> list[PropertyListing]:
        """Fetch listings and return only normalized models."""

