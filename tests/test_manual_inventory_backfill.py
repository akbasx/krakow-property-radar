"""Manual saved-HTML backfill stays local, event-free, and idempotent."""

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import ListingRecord, NotificationOutboxRecord, PriceHistoryRecord
from app.filters import HardFilterEngine
from app.inventory import backfill_cli
from app.inventory.backfill import parse_all_manual_backfill, parse_manual_backfill
from app.inventory.backfill_report import calculate_backfill_coverage, format_backfill_coverage
from app.inventory.service import InventoryService
from app.recommendations.service import RecommendationSettings
from tests.test_otodom_html_import import card, page

OBSERVED_AT = datetime(2026, 9, 19, 12, 0, tzinfo=UTC)


def _service(tmp_path: Path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'manual.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    return (
        engine,
        repository,
        InventoryService(
            repository, HardFilterEngine(load_search_profile("config/search_profile.yaml"))
        ),
    )


def test_local_html_backfill_is_idempotent_and_creates_no_notification_intent(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "otodom"
    directory.mkdir()
    (directory / "first.html").write_text(page(card()), encoding="utf-8")
    (directory / "again.html").write_text(page(card()), encoding="utf-8")
    parsed = parse_manual_backfill("otodom", directory, observed_at=OBSERVED_AT)
    engine, repository, service = _service(tmp_path)

    first = service.import_seeds(parsed.seeds)
    second = service.import_seeds(parsed.seeds)

    assert (parsed.files_processed, parsed.cards_found, len(parsed.seeds), parsed.duplicates) == (
        2,
        2,
        1,
        1,
    )
    assert (first.created, first.updated) == (1, 0)
    assert (second.created, second.updated) == (0, 1)
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ListingRecord)) == 1
        assert session.scalar(select(func.count()).select_from(PriceHistoryRecord)) == 0
        assert session.scalar(select(func.count()).select_from(NotificationOutboxRecord)) == 0
    engine.dispose()


def test_repeated_no_id_url_across_files_deduplicates_despite_title_or_tracking_changes(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "otodom"
    directory.mkdir()
    (directory / "first.html").write_text(
        page(card(canonical_id=False, title="First title")), encoding="utf-8"
    )
    (directory / "overlap.html").write_text(
        page(
            card(canonical_id=False, title="Updated title").replace(
                "?tracking=x", "?utm_campaign=overlap"
            )
        ),
        encoding="utf-8",
    )

    parsed = parse_manual_backfill("otodom", directory, observed_at=OBSERVED_AT)

    assert (parsed.cards_found, len(parsed.seeds), parsed.duplicates) == (2, 1, 1)


def test_bad_file_isolated_and_empty_domiporta_source_is_supported(tmp_path: Path) -> None:
    directory = tmp_path / "otodom"
    directory.mkdir()
    (directory / "valid.html").write_text(page(card()), encoding="utf-8")
    (directory / "broken.html").write_bytes(b"\xff\xfe\x00")

    parsed = parse_manual_backfill("otodom", directory, observed_at=OBSERVED_AT)
    unsupported = parse_manual_backfill("domiporta", tmp_path / "domiporta")

    assert (parsed.files_processed, parsed.files_failed, len(parsed.seeds)) == (2, 1, 1)
    assert unsupported.unsupported_sources == ()
    assert unsupported.files_processed == 0


def test_all_only_reads_known_local_source_directories(tmp_path: Path) -> None:
    root = tmp_path / "manual_inventory"
    (root / "otodom").mkdir(parents=True)
    (root / "otodom" / "page.html").write_text(page(card()), encoding="utf-8")
    (root / "domiporta").mkdir()

    parsed = parse_all_manual_backfill(root, observed_at=OBSERVED_AT)

    assert len(parsed.seeds) == 1
    assert parsed.unsupported_sources == ()


def test_coverage_report_and_buyer_ranking_use_seeded_inventory(tmp_path: Path) -> None:
    directory = tmp_path / "otodom"
    directory.mkdir()
    (directory / "page.html").write_text(page(card()), encoding="utf-8")
    engine, repository, service = _service(tmp_path)
    service.import_seeds(parse_manual_backfill("otodom", directory, observed_at=OBSERVED_AT).seeds)

    report = calculate_backfill_coverage(
        repository,
        load_search_profile("config/search_profile.yaml"),
        RecommendationSettings(max_age_days=10_000),
    )

    assert report.known == 1
    assert report.by_source == {"otodom": 1}
    assert report.apartments == 1
    assert "Known inventory: 1" in format_backfill_coverage(report)
    engine.dispose()


def test_generic_backfill_command_uses_local_html_and_suppresses_notifications(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    directory = tmp_path / "otodom"
    directory.mkdir()
    (directory / "page.html").write_text(page(card()), encoding="utf-8")
    engine = create_database_engine(f"sqlite:///{tmp_path / 'cli.db'}")
    monkeypatch.setattr(backfill_cli, "create_database_engine", lambda: engine)
    # Keep the real OS lock, rooted beside this test's temporary database.
    monkeypatch.setattr(
        "app.recommendations.lock.__file__", str(tmp_path / "app/recommendations/lock.py")
    )

    assert backfill_cli.main(["--source", "otodom", "--path", str(directory)]) == 0
    assert (tmp_path / "logs/property_radar.lock").is_file()

    output = capsys.readouterr().out
    assert "Valid listings: 1" in output
    assert "Telegram: suppressed" in output
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(NotificationOutboxRecord)) == 0
    engine.dispose()
