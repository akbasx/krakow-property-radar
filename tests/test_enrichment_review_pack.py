from types import SimpleNamespace

from app.monitoring import enrichment_review_pack
from app.monitoring.enrichment_queue import EnrichmentEntry
from app.recommendations.followup import FollowupStatus
from app.scoring import RecommendationClass


def _queue_entry(listing_id: int, *, url: str | None = None) -> EnrichmentEntry:
    listing = SimpleNamespace(source="local", district="Kliny", city="Kraków")
    assessment = SimpleNamespace(
        recommendation_class=RecommendationClass.STRONG_CANDIDATE, ranking_score=75
    )
    candidate = SimpleNamespace(
        database_id=listing_id,
        listing=listing,
        buyer_assessment=assessment,
        confirmed_cluster_size=1,
        possible_duplicate_ids=(),
    )
    return EnrichmentEntry(
        candidate,
        SimpleNamespace(status=FollowupStatus.NEW),
        ("elevator", "balcony / terrace"),
        url,
    )


def test_review_pack_reuses_queue_order_and_expected_missing_filename(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(enrichment_review_pack, "_INPUT_DIRECTORY", tmp_path)
    ordered = [_queue_entry(20), _queue_entry(3)]
    monkeypatch.setattr(
        enrichment_review_pack, "build_queue", lambda repository, limit: ordered[:limit]
    )

    entries = enrichment_review_pack.build_review_pack(object(), limit=1)

    assert [entry.queue_entry.candidate.database_id for entry in entries] == [20]
    assert entries[0].input_path == tmp_path / "20.txt"
    assert entries[0].input_status == "MISSING"
    assert "URL: unavailable" in enrichment_review_pack.format_review_pack(entries)


def test_review_pack_recognizes_ready_text_html_and_invalid_files(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(enrichment_review_pack, "_INPUT_DIRECTORY", tmp_path)
    (tmp_path / "1.txt").write_text("Winda.", encoding="utf-8")
    (tmp_path / "2.html").write_text("<p>Balkon</p>", encoding="utf-8")
    (tmp_path / "3.txt").write_bytes(b"\xff")

    ready_text = enrichment_review_pack._review_entry(_queue_entry(1))
    ready_html = enrichment_review_pack._review_entry(_queue_entry(2))
    invalid = enrichment_review_pack._review_entry(_queue_entry(3))

    assert (ready_text.input_status, ready_text.proposal.facts["elevator"].value) == ("READY", True)
    assert (ready_html.input_status, ready_html.proposal.facts["balcony"].value) == ("READY", True)
    assert invalid.input_status == "INVALID"


def test_review_pack_summarizes_proposal_ambiguity_and_next_action(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(enrichment_review_pack, "_INPUT_DIRECTORY", tmp_path)
    (tmp_path / "1.txt").write_text(
        "Powierzchnia dodatkowa: balkon (79 m²). Ogródka z tarasem.", encoding="utf-8"
    )

    review = enrichment_review_pack._review_entry(_queue_entry(1, url="https://example.test/1"))
    output = enrichment_review_pack.format_review_pack([review])

    assert "Input status: READY" in output
    assert "ambiguous: 1" in output
    assert "Next action: review proposal" in output
    assert "URL: https://example.test/1" in output


def test_manifest_is_the_only_optional_write(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(enrichment_review_pack, "_INPUT_DIRECTORY", tmp_path)
    review = enrichment_review_pack._review_entry(_queue_entry(1))

    manifest = enrichment_review_pack._write_manifest([review])

    assert manifest == tmp_path / "review_pack.txt"
    expected = enrichment_review_pack.format_review_pack([review]) + "\n"
    assert manifest.read_text(encoding="utf-8") == expected
