"""Launch previews use synthetic SQLite only and cannot contact external services."""

import json
import socket
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import (
    BuyerPropertyFollowup,
    ListingRecord,
    PropertyCluster,
    PropertyClusterMember,
    RecommendationRecord,
)
from app.monitoring.telegram_v2_launch import (
    build_preview,
    format_markdown,
    main,
    select_top_n,
)
from app.recommendations.service import RecommendationService
from app.telegram.client import TelegramClient
from app.telegram.settings import BuyerSettings, TelegramSettings
from tests.test_recommendations import listing

NOW = datetime(2026, 10, 5, 12, tzinfo=UTC)
PROFILE = "config/search_profile.yaml"


@pytest.fixture(autouse=True)
def forbid_network_and_credentials(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Preview attempted network/credential access")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(httpx.Client, "request", forbidden)
    monkeypatch.setattr(TelegramClient, "_post", forbidden)
    monkeypatch.setattr(TelegramSettings, "from_environment", forbidden)
    monkeypatch.setattr(BuyerSettings, "from_environment", forbidden)
    monkeypatch.setattr("app.analytics.market_benchmark.load_dotenv", forbidden)
    monkeypatch.setattr("app.recommendations.service.load_dotenv", forbidden)


@pytest.fixture
def inventory(tmp_path):
    path = tmp_path / "inventory #1.db"
    engine = create_database_engine(f"sqlite:///{path}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    yield path, repository
    engine.dispose()


def add(repository, identity, *, age=0, **changes):
    repository.upsert_observation(
        listing(source_listing_id=str(identity), **changes), observed_at=NOW - timedelta(days=age)
    )
    with repository.session_factory() as session:
        return session.scalar(
            select(ListingRecord.id).where(ListingRecord.source_listing_id == str(identity))
        )


def cluster(repository, ids, match_type="PROBABLE"):
    with repository.session_factory.begin() as session:
        record = PropertyCluster(created_at=NOW, updated_at=NOW)
        session.add(record)
        session.flush()
        for identity in ids:
            session.add(
                PropertyClusterMember(
                    cluster_id=record.id,
                    listing_id=identity,
                    match_type=match_type,
                    match_score=100,
                    evidence_json="{}",
                    created_at=NOW,
                )
            )
        return record.id


@pytest.mark.parametrize("count,expected", [(0, 0), (7, 7), (20, 20), (27, 20)])
def test_top_n_cardinality_determinism_and_no_writes(inventory, count, expected):
    path, repository = inventory
    for identity in range(count):
        add(repository, identity)
    before = path.read_bytes()
    queries = []

    def audit_sql(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)
        assert statement.lstrip().split()[0].upper() in {"SELECT", "PRAGMA", "BEGIN"}

    from sqlalchemy import Engine

    event.listen(Engine, "before_cursor_execute", audit_sql)
    try:
        first = build_preview(path, PROFILE, as_of=NOW)
        second = build_preview(path, PROFILE, as_of=NOW)
    finally:
        event.remove(Engine, "before_cursor_execute", audit_sql)
    assert first == second
    assert len(first["selected"]) == expected
    assert path.read_bytes() == before
    assert queries
    assert first["launch_ready"] is False
    assert [item["listing_id"] for item in first["selected"]] == list(range(1, expected + 1))


def test_confirmed_dedup_and_possible_not_suppressed(inventory):
    path, repository = inventory
    ids = [add(repository, value) for value in range(5)]
    confirmed = cluster(repository, ids[:2])
    cluster(repository, ids[2:4], "POSSIBLE")
    preview = build_preview(path, PROFILE, as_of=NOW)
    assert len(preview["selected"]) == 4
    assert {item["listing_id"] for item in preview["selected"]} == set(ids) - {ids[1]}
    assert preview["suppressed_duplicates"][0]["cluster_id"] == confirmed


def test_representative_prefers_usable_link_for_equal_scores(inventory):
    path, repository = inventory
    bad = add(repository, "bad", url="not-a-link")
    good = add(repository, "good", url="https://example.org/offer/good")
    cluster(repository, [bad, good])
    preview = build_preview(path, PROFILE, as_of=NOW)
    assert [item["listing_id"] for item in preview["selected"]] == [good]
    assert preview["suppressed_duplicates"][0]["listing_id"] == bad
    assert "no locally usable URL" in preview["suppressed_duplicates"][0]["reason"]


def test_filter_runs_before_confirmed_representative_selection(inventory):
    path, repository = inventory
    rejected = add(repository, "rejected", has_parking=False, street="Complete address")
    valid = add(repository, "valid")
    cluster(repository, [rejected, valid])
    preview = build_preview(path, PROFILE, as_of=NOW)
    assert [item["listing_id"] for item in preview["selected"]] == [valid]
    assert preview["excluded"] == [{"listing_id": rejected, "reason": "hard_filter_reject"}]


def test_unknown_parking_is_not_promoted_to_confirmed(inventory):
    path, repository = inventory
    add(repository, "unknown", has_parking=None)
    preview = build_preview(path, PROFILE, as_of=NOW)
    for item in preview["selected"]:
        assert item["listing"]["has_parking"] is None
        assert any("Parking unknown" in warning for warning in item["warnings"])
    assert preview["selected"] or any(
        row["reason"] == "low_priority" for row in preview["excluded"]
    )


def test_verified_facts_are_used_without_mutating_source(inventory):
    from app.database.models import ManualListingEnrichment

    path, repository = inventory
    identity = add(repository, "verified", has_parking=None, construction_year=None)
    with repository.session_factory.begin() as session:
        session.add(
            ManualListingEnrichment(
                listing_id=identity,
                parking_status="confirmed",
                construction_year=2021,
                condition="modern",
                verified_at=NOW,
                updated_at=NOW,
            )
        )
    before = path.read_bytes()
    preview = build_preview(path, PROFILE, as_of=NOW)
    assert preview["selected"][0]["listing"]["has_parking"] is True
    assert preview["selected"][0]["listing"]["construction_year"] == 2021
    assert path.read_bytes() == before


def test_incompatible_schema_is_not_migrated(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE listings (id INTEGER PRIMARY KEY)")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="schema"):
        build_preview(path, PROFILE, as_of=NOW)
    assert path.read_bytes() == before


def test_representative_reuses_completeness_and_stable_ties(inventory):
    _, repository = inventory
    first = add(repository, "first")
    second = add(repository, "second")
    service = RecommendationService(repository, load_search_profile(PROFILE))
    candidates = service.launch_inventory_candidates(now=NOW, excluded=[])
    richer = replace(
        candidates[1],
        listing=candidates[1].listing.model_copy(
            update={"total_floors": 7, "neighbourhood": "extra detail"}
        ),
    )
    selected, _ = select_top_n(service, [richer, candidates[0]], {first: 1, second: 1})
    assert selected[0].database_id == second
    selected, _ = select_top_n(service, list(reversed(candidates)), {first: 1, second: 1})
    assert selected[0].database_id == first


def test_buyer_score_precedes_link_quality(inventory):
    _, repository = inventory
    first = add(repository, "first", url="invalid-link")
    second = add(repository, "second")
    service = RecommendationService(repository, load_search_profile(PROFILE))
    candidates = service.launch_inventory_candidates(now=NOW, excluded=[])
    stronger = replace(
        candidates[0],
        buyer_assessment=replace(
            candidates[0].buyer_assessment, ranking_score=100, personal_score=100
        ),
    )
    selected, _ = select_top_n(service, [candidates[1], stronger], {first: 1, second: 1})
    assert selected[0].database_id == first


def test_invalid_hard_rejected_and_legacy_rejected_excluded(inventory):
    path, repository = inventory
    valid = add(repository, "valid")
    add(repository, "no-parking", has_parking=False)
    invalid = add(repository, "invalid")
    rejected = add(repository, "rejected")
    with repository.session_factory.begin() as session:
        session.get(ListingRecord, invalid).area_m2 = -10
        session.add(
            BuyerPropertyFollowup(
                listing_id=rejected, status="REJECTED", created_at=NOW, updated_at=NOW
            )
        )
    preview = build_preview(path, PROFILE, as_of=NOW)
    assert [item["listing_id"] for item in preview["selected"]] == [valid]
    assert {row["reason"] for row in preview["excluded"]} == {
        "ValidationError",
        "hard_filter_reject",
        "legacy_buyer_reject",
    }


def test_old_inventory_and_history_do_not_hide_launch_candidates(inventory):
    path, repository = inventory
    identity = add(repository, "old", age=70)
    with repository.session_factory.begin() as session:
        session.add(
            RecommendationRecord(
                listing_id=identity,
                recommended_at=NOW,
                score=100,
                price_pln=550_000,
                tier="HIGHLY_RECOMMENDED",
                features="[]",
            )
        )
    preview = build_preview(path, PROFILE, as_of=NOW)
    assert len(preview["selected"]) == 1
    assert "Stale observation" in " ".join(preview["selected"][0]["warnings"])


def test_json_markdown_cli_and_no_launch_switch(inventory, capsys):
    path, repository = inventory
    add(repository, "one")
    args = ["preview", "--database", str(path), "--profile", PROFILE, "--as-of", NOW.isoformat()]
    assert main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert "telegram_html" in preview["selected"][0]
    assert "Duplicate decisions" in format_markdown(preview)
    assert main([*args, "--format", "markdown"]) == 0
    assert "Expected Telegram HTML" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main([*args, "--send"])


@pytest.mark.parametrize("limit", [0, -1, 21])
def test_invalid_limits(inventory, limit):
    path, _ = inventory
    with pytest.raises(ValueError):
        build_preview(path, PROFILE, as_of=NOW, limit=limit)


def test_requires_existing_explicit_database_and_aware_time(tmp_path):
    missing = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        build_preview(missing, PROFILE, as_of=NOW)
    assert not missing.exists()
    with pytest.raises(ValueError, match="timezone"):
        build_preview(missing, PROFILE, as_of=NOW.replace(tzinfo=None))
    with pytest.raises(SystemExit):
        main(["preview"])


def test_read_only_sqlite_mode_and_query_only_enforced(inventory, monkeypatch):
    path, repository = inventory
    add(repository, "one")
    original = RecommendationService.launch_inventory_candidates

    def probe(service, **kwargs):
        with service.repository.session_factory() as session:
            with pytest.raises(Exception, match="readonly"):
                session.connection().exec_driver_sql("DELETE FROM listings")
        return original(service, **kwargs)

    monkeypatch.setattr(RecommendationService, "launch_inventory_candidates", probe)
    assert len(build_preview(path, PROFILE, as_of=NOW)["selected"]) == 1
    with sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True) as connection:
        assert connection.execute("SELECT count(*) FROM listings").fetchone()[0] == 1


@pytest.mark.parametrize("match_type", ["EXACT", "PROBABLE", "POSSIBLE"])
def test_integrated_launch_matches_original_assessment_with_bounded_reads(inventory, match_type):
    from app.database.models import ManualListingEnrichment
    from benchmarks.buyer_ranking import canonical_candidates
    from benchmarks.ranking_reference import historical_module

    path, repository = inventory
    ids = [add(repository, value, condition="new" if value % 2 else "modern")
           for value in range(40)]
    cluster(repository, ids[:2], match_type)
    with repository.session_factory.begin() as session:
        # The raw canonical owner supplies cluster facts; the nonowner's
        # conflicting overlay must not leak into either assessment path.
        for identity, parking in zip(ids[:2], ["confirmed", "not_available"], strict=True):
            session.add(ManualListingEnrichment(
                listing_id=identity, parking_status=parking, condition="developer_standard",
                construction_year=2021, verified_at=NOW, updated_at=NOW,
            ))
    profile = load_search_profile(PROFILE)
    old_class = historical_module(
        "app/recommendations/service.py", "0ecf3d29d7e888d0c330c8ad1beb3a468892c05e"
    ).RecommendationService
    old_excluded = []
    original = old_class(repository, profile).launch_inventory_candidates(
        now=NOW, excluded=old_excluded
    )
    queries = []
    engine = repository.session_factory.kw["bind"]

    def audit(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)

    before = path.read_bytes()
    event.listen(engine, "before_cursor_execute", audit)
    try:
        excluded = []
        integrated = RecommendationService(repository, profile).launch_inventory_candidates(
            now=NOW, excluded=excluded
        )
    finally:
        event.remove(engine, "before_cursor_execute", audit)
    assert canonical_candidates(integrated) == canonical_candidates(original)
    assert excluded == old_excluded == []
    assert len(queries) <= 15
    assert all(query.lstrip().upper().startswith(("SELECT", "PRAGMA")) for query in queries)
    assert path.read_bytes() == before
    assert integrated[0].market_context is not None


def test_integrated_launch_invalid_cluster_preserves_exclusions(inventory):
    from benchmarks.ranking_reference import historical_module

    path, repository = inventory
    ids = [add(repository, value) for value in range(3)]
    cluster(repository, ids[:2])
    with repository.session_factory.begin() as session:
        session.get(ListingRecord, ids[1]).area_m2 = -10
    profile = load_search_profile(PROFILE)
    old_class = historical_module(
        "app/recommendations/service.py", "0ecf3d29d7e888d0c330c8ad1beb3a468892c05e"
    ).RecommendationService
    for service_class in (old_class, RecommendationService):
        excluded = []
        candidates = service_class(repository, profile).launch_inventory_candidates(
            now=NOW, excluded=excluded
        )
        assert [item.database_id for item in candidates] == [ids[2]]
        assert excluded == [{"listing_id": identity, "reason": "ValidationError"}
                            for identity in ids[:2]]
    before = path.read_bytes()
    preview = build_preview(path, PROFILE, as_of=NOW)
    assert [item["listing_id"] for item in preview["selected"]] == [ids[2]]
    assert path.read_bytes() == before


def test_corrected_source_facts_feed_integrated_clusters_ranking_and_preview(
    inventory, monkeypatch,
):
    from app.analytics import BenchmarkSettings
    from app.deduplication.cross_source import ClusterService
    from app.inventory.olx_html import OlxHtmlSnapshotParser
    from app.models.property_listing import PropertyCondition
    from app.normalize import effective_property_condition
    from app.normalize.location import corroborated_street
    from benchmarks.buyer_ranking import canonical_candidates
    from benchmarks.ranking_reference import ranking_implementation
    from tests.test_olx_html_import import card, page

    path, repository = inventory
    title = "Nowe mieszkanie 4 pokoje | stan deweloperski | 7 150 zł miesięcznego przychodu"
    parsed = OlxHtmlSnapshotParser().parse_html(page(card(
        title=title, price="884 000 zł", area="110 m²", location="Krakow, Dębniki",
    )), observed_at=NOW).seeds[0].listing
    street = corroborated_street("ul. Polna marketing text", "Krakow, ul. Polna")
    values = parsed.model_dump(exclude={"price_per_m2_pln"})
    values.update(
        street=street, has_parking=True, has_garden=True, construction_year=2021,
        condition=effective_property_condition(explicit=PropertyCondition.NEW, title=parsed.title),
    )
    corrected = type(parsed).model_validate(values)
    assert (corrected.price_pln, corrected.city, corrected.street, corrected.condition) == (
        884_000, "Kraków", "ul. Polna", PropertyCondition.DEVELOPER_STANDARD,
    )
    clusters = ClusterService(repository.session_factory)
    for item in (corrected, corrected.model_copy(update={
        "source": "gratka", "source_listing_id": "synthetic-corrected-alternative",
    })):
        repository.upsert_seeded_inventory(item, first_seen_at=NOW, last_seen_at=NOW)
        clusters.assign_listing(item.source, item.source_listing_id)
    monkeypatch.setattr(BenchmarkSettings, "from_environment", lambda: BenchmarkSettings())
    results = []
    for reference in ("2a85b9b63232f6875dc541686cc095e5ee045404", None):
        with ranking_implementation(reference) as service_class:
            results.append(service_class(repository, load_search_profile(PROFILE))
                           .buyer_ranking_candidates(now=NOW))
    assert canonical_candidates(results[0]) == canonical_candidates(results[1])
    assert len(results[1]) == 1
    assert results[1][0].buyer_assessment.detected_condition is PropertyCondition.DEVELOPER_STANDARD
    assert "Condition confirmed: new" not in results[1][0].opportunity.reasons
    before = path.read_bytes()
    preview = build_preview(path, PROFILE, as_of=NOW)
    assert len(preview["selected"]) == 1
    assert len(preview["suppressed_duplicates"]) == 1
    assert preview["selected"][0]["listing"]["price_pln"] == 884_000
    assert path.read_bytes() == before
