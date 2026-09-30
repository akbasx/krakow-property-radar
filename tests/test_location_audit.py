"""Read-only single-listing location audit tests."""

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import ListingRecord
from app.monitoring.location_audit import main
from app.sources import MockSourceAdapter


def test_location_audit_is_read_only_and_explains_distant_listing(
    tmp_path, monkeypatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    data_directory = tmp_path / "data"
    data_directory.mkdir()
    database_path = data_directory / "property_radar.db"
    engine = create_database_engine(f"sqlite:///{database_path}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    listing = MockSourceAdapter().fetch_listings()[0].model_copy(
        update={
            "source": "local",
            "source_listing_id": "klaj-example",
            "city": "Kłaj",
            "price_pln": 600_000,
            "area_m2": 120.0,
        }
    )
    repository.upsert_observation(listing)
    with repository.session_factory() as session:
        before = session.scalar(select(func.count()).select_from(ListingRecord))

    assert main(["--listing-id", "1"]) == 0
    output = capsys.readouterr().out
    assert "Location class: OUTSIDE_TARGET_AREA" in output
    assert "Location penalty: 15" in output
    assert "Final buyer tier: LOW_PRIORITY" in output
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ListingRecord)) == before
        record = session.get(ListingRecord, 1)
        assert record.opportunity_score is None
    engine.dispose()
