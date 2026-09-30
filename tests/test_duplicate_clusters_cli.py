"""Read-only POSSIBLE duplicate audit CLI tests."""

import json

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import ListingRecord
from app.monitoring.duplicate_clusters import main
from app.sources import MockSourceAdapter


def _possible_pair():
    baseline = MockSourceAdapter().fetch_listings()[0]
    first = baseline.model_copy(
        update={
            "source": "otodom",
            "source_listing_id": "ID4D7P6",
            "title": "Four rooms promotion",
            "city": "Kraków",
            "district": None,
            "floor": None,
            "construction_year": None,
            "price_pln": 842_550,
            "area_m2": 60.79,
            "rooms": 4,
        }
    )
    second = first.model_copy(
        update={
            "source": "nieruchomosci_online",
            "source_listing_id": "26976500",
            "title": "Apartment with parking",
        }
    )
    return first, second


def test_possible_json_cli_is_limited_filtered_and_read_only(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    data_directory = tmp_path / "data"
    data_directory.mkdir()
    engine = create_database_engine(f"sqlite:///{data_directory / 'property_radar.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    first, second = _possible_pair()
    repository.upsert_observation(first, observed_at=first.fetched_at)
    repository.upsert_observation(second, observed_at=second.fetched_at)
    with repository.session_factory() as session:
        count_before = session.scalar(select(func.count()).select_from(ListingRecord))

    assert main(
        [
            "--possible",
            "--listing-id",
            "1",
            "--min-score",
            "75",
            "--limit",
            "1",
            "--json",
        ]
    ) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["candidate_count"] == 1
    assert len(payload["candidates"]) == 1
    candidate = payload["candidates"][0]
    assert candidate["assessment"]["match_type"] == "POSSIBLE"
    assert candidate["assessment"]["score"] == 75
    assert candidate["pair"] == {"listing_a_id": 1, "listing_b_id": 2}
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ListingRecord)) == count_before
    engine.dispose()


def test_existing_cluster_cli_default_still_runs(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    data_directory = tmp_path / "data"
    data_directory.mkdir()
    engine = create_database_engine(f"sqlite:///{data_directory / 'property_radar.db'}")
    initialize_database(engine)

    assert main([]) == 0
    assert capsys.readouterr().out == ""
    engine.dispose()


def test_same_source_possible_audit_is_read_only(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    data_directory = tmp_path / "data"
    data_directory.mkdir()
    engine = create_database_engine(f"sqlite:///{data_directory / 'property_radar.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    first, _ = _possible_pair()
    first = first.model_copy(update={
        "description": "Pradnik Bialy, Krakow, malopolskie\nListing details",
    })
    second = first.model_copy(update={
        "source_listing_id": "another-unit",
        "area_m2": 60.82,
        "price_pln": 842_600,
    })
    repository.upsert_observation(first, observed_at=first.fetched_at)
    repository.upsert_observation(second, observed_at=second.fetched_at)
    with repository.session_factory() as session:
        before = session.scalar(select(func.count()).select_from(ListingRecord))

    assert main(["--possible", "--listing-id", "1", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["candidate_count"] == 1
    assert payload["candidates"][0]["assessment"]["match_type"] == "POSSIBLE"
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ListingRecord)) == before
    engine.dispose()
