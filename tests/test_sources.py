"""Tests for the normalized source adapter boundary."""

from app.models.property_listing import PropertyListing, TransactionType
from app.sources import MockSourceAdapter, SourceAdapter


def test_mock_source_implements_source_adapter() -> None:
    adapter = MockSourceAdapter()

    assert isinstance(adapter, SourceAdapter)
    assert adapter.source_name == "mock"


def test_mock_source_returns_normalized_sale_listings() -> None:
    listings = MockSourceAdapter().fetch_listings()

    assert len(listings) == 10
    assert all(isinstance(listing, PropertyListing) for listing in listings)
    assert all(listing.source == "mock" for listing in listings)
    assert all(listing.transaction_type is TransactionType.SALE for listing in listings)

