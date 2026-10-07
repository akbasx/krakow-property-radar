"""Synthetic maintenance backend and disposable DBs only; never inspect production."""

import copy
import shutil
import sqlite3
from contextlib import nullcontext
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database.models import Base, ListingRecord
from scripts import enrichment_data as engine
from scripts import headless_enrichment as runner
from scripts import headless_remediation as shared
from scripts import remediation_data as data
from tests import test_maintenance_session as maintenance

TOOL = {"revision": "test", "code_hash": "test"}


class Crash(BaseException):
    pass


def mutate(database, sql, args=()):
    with sqlite3.connect(database) as c:
        c.execute(sql, args)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    for key in ("TELEGRAM_ALLOWED_USER_IDS", "TELEGRAM_PRIMARY_BUYER_ID", "TELEGRAM_BUYER_LABELS"):
        monkeypatch.delenv(key, raising=False)
    root = maintenance.root.__wrapped__(tmp_path)
    (root / "config").mkdir()
    shutil.copyfile("config/search_profile.yaml", root / "config/search_profile.yaml")
    database = root / "data/property_radar.db"
    orm = create_engine(f"sqlite:///{database.as_posix()}")
    Base.metadata.create_all(orm)
    now = datetime.now(UTC).replace(tzinfo=None)
    with Session(orm) as session:
        for i in range(1, 75):
            title = (
                "Dom z garażem"
                if i <= 33
                else "Budynek z 2004 roku"
                if i <= 46
                else "Mieszkanie stan deweloperski"
            )
            session.add(
                ListingRecord(
                    id=i,
                    source="otodom",
                    source_listing_id=f"test-{i}",
                    transaction_type="sale",
                    title=title,
                    url=f"https://example.invalid/{i}",
                    property_type="apartment",
                    market_type="secondary",
                    price_pln=700000,
                    area_m2=70,
                    rooms=3,
                    city="Kraków",
                    fetched_at=now,
                    first_seen_at=now,
                    last_seen_at=now,
                    inventory_origin="MONITORED",
                    opportunity_score=1,
                    opportunity_tier="HIGHLY_RECOMMENDED",
                    is_shortlisted=True,
                    scoring_reasons="[]",
                    scoring_cautions="[]",
                    parking_description="Existing parking text" if i <= 33 else None,
                )
            )
        session.commit()
    orm.dispose()
    mutate(
        database,
        "INSERT INTO property_clusters(id,created_at,updated_at) "
        "VALUES(1,'2026-01-01','2026-01-01')",
    )
    for i in [1, 74]:
        mutate(
            database,
            "INSERT INTO property_cluster_members"
            "(cluster_id,listing_id,match_type,match_score,evidence_json,created_at) "
            "VALUES(1,?,'EXACT',100,'{}','2026-01-01')",
            (i,),
        )
    entries = []
    with data.readonly(database) as c:
        rows = {r["id"]: r for r in data.rows(c, "listings")}
        members = data.rows(c, "property_cluster_members")
        for i in range(1, 74):
            field = "parking" if i <= 33 else "year" if i <= 46 else "condition"
            proposed = (
                True if field == "parking" else 2004 if field == "year" else "developer_standard"
            )
            detail = {"year_kind": "construction", "future": False, "planned": False}
            evidence = [
                {
                    "value": proposed,
                    "confidence": "HIGH",
                    "details": detail,
                    "excerpt": rows[i]["title"],
                    "evidence_type": "stored.title",
                    "extraction_rule": "parking.offer_attached"
                    if field == "parking"
                    else "year.building_from"
                    if field == "year"
                    else "condition.explicit_phrase",
                }
            ]
            cluster_ids, related, membership = ([1], [1, 74], members) if i == 1 else ([], [i], [])
            columns = {k: rows[i][k] for k in ["title", "description", "parking_description"]}
            entry = {
                "listing_id": i,
                "source": "otodom",
                "source_listing_id": f"test-{i}",
                "expected_url": rows[i]["url"],
                "field": field,
                "target_column": engine.FIELDS[field],
                "expected_current_value": None,
                "proposed_value": proposed,
                "evidence_type": ["stored.title"],
                "evidence_summary": [rows[i]["title"]],
                "extraction_rule": [evidence[0]["extraction_rule"]],
                "confidence": "HIGH",
                "evidence": evidence,
                "review_disposition": "APPROVE",
                "reviewer_rationale": "Explicit reviewed property fact",
                "conflicting_evidence": [],
                "evidence_state_guard": {
                    "columns": list(columns),
                    "sha256": data.digest(columns),
                    "require_same_assertion_scope": True,
                },
                "manual_state_guard": {
                    "require_no_target_override_on_any_member": True,
                    "member_states": [
                        {
                            "listing_id": j,
                            "row_present": False,
                            "row_sha256": None,
                            "target_override_present": False,
                        }
                        for j in related
                    ],
                },
                "cluster_state_guard": {
                    "cluster_ids": cluster_ids,
                    "member_listing_ids": related,
                    "membership_rows_sha256": data.digest(membership),
                    "known_target_facts": [],
                    "require_membership_and_target_facts_unchanged": True,
                    "no_member_or_representative_write": True,
                },
            }
            if field == "parking":
                entry["reviewed_parking_metadata"] = [
                    {
                        "parking_type": "garage",
                        "payment": "quoted_price",
                        "quoted_price_pln": 1 if i == 1 else 100000,
                    }
                ]
            entries.append(entry)
    reviewed = tmp_path / "reviewed.json"
    reviewed.write_bytes(data.canonical({"production_root": str(root), "entries": entries}))
    monkeypatch.setattr(engine, "REVIEW_SHA256", data.file_hash(reviewed))
    monkeypatch.setattr(engine, "REVIEW_ENTRIES_SHA256", data.digest(entries))
    audit = tmp_path / "operation"
    manifest = runner.plan(
        root,
        database,
        reviewed,
        engine.REVIEW_SHA256,
        audit,
        revision_reader=lambda _: "test",
        tool_reader=lambda: TOOL,
    )
    backend = maintenance.Backend(root)
    backend.keep_children = False
    return root, database, reviewed, manifest, backend


def operation(setup, **kwargs):
    root, _, _, manifest, backend = setup
    adapter = shared.Maintenance(
        root,
        backend,
        timeout=0,
        gate=lambda *a, **k: nullcontext(),
        database_probe=lambda: {"readable": True, "exclusive": False},
    )
    return runner.Runner(
        manifest,
        adapter,
        revision_reader=lambda _: "test",
        tool_reader=lambda: TOOL,
        health_seconds=0,
        **kwargs,
    )


def prepared(setup):
    root, database, _, manifest, _ = setup
    entries = shared.unseal(manifest)["entries"]
    with data.readonly(database) as c:
        entries = engine.revalidate(c, entries)
        derived, diagnostic = engine.derived_state(
            c, entries, root / "config/search_profile.yaml", "2026-10-07 20:00:00"
        )
    return entries, derived, diagnostic


def test_hash_mismatch(setup):
    with pytest.raises(data.Stop, match="SHA-256"):
        engine.load_review(setup[2], "0" * 64)


@pytest.mark.parametrize(
    "change,match",
    [
        (lambda r: r["entries"].pop(), "73"),
        (lambda r: r["entries"][0].update(review_disposition="DEFER_REVIEW"), "non-APPROVE"),
        (lambda r: r["entries"][0].pop("manual_state_guard"), "Missing reviewed"),
        (
            lambda r: r["entries"][33]["evidence"][0]["details"].update(year_kind="renovation"),
            "year semantics",
        ),
        (lambda r: r["entries"][46].update(proposed_value="new"), "conflicting reviewed"),
        (
            lambda r: r["entries"][0]["evidence"][0].update(extraction_rule="parking.context_only"),
            "attached",
        ),
    ],
)
def test_invalid_review_fails_even_with_supplied_hash(setup, monkeypatch, change, match):
    value = shared.read_json(setup[2])
    change(value)
    setup[2].write_bytes(data.canonical(value))
    monkeypatch.setattr(engine, "REVIEW_SHA256", data.file_hash(setup[2]))
    with pytest.raises(data.Stop, match=match):
        engine.load_review(setup[2], engine.REVIEW_SHA256)


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE listings SET has_parking=1 WHERE id=1",
        "DELETE FROM listings WHERE id=2",
        "UPDATE listings SET source='olx' WHERE id=2",
        "UPDATE listings SET source_listing_id='changed' WHERE id=2",
        "UPDATE listings SET url='https://example.invalid/changed' WHERE id=2",
        "UPDATE listings SET description='Public parking only' WHERE id=2",
        "UPDATE listings SET has_parking=0 WHERE id=74",
        "INSERT INTO manual_listing_enrichments(listing_id,parking_status,verified_at,updated_at) "
        "VALUES(1,'not_available','2026-01-01','2026-01-01')",
        "INSERT INTO manual_listing_enrichments(listing_id,parking_status,verified_at,updated_at) "
        "VALUES(74,'not_available','2026-01-01','2026-01-01')",
        "UPDATE property_cluster_members SET match_score=90 WHERE listing_id=1",
    ],
)
def test_any_drift_aborts_before_maintenance(setup, sql):
    mutate(setup[1], sql)
    before = data.capture(setup[1])
    with pytest.raises(data.Stop, match="drift"):
        operation(setup).run(execute=True)
    assert data.capture(setup[1]) == before
    assert not setup[4].mutations and not (setup[0] / ".maintenance/active").exists()


def test_success_exact_scope_side_effects_metadata_and_restore(setup):
    before = data.capture(setup[1])
    with data.readonly(setup[1]) as c:
        old = {r["id"]: r for r in data.rows(c, "listings")}
    operation(setup).run(execute=True)
    state = shared.unseal(setup[3].parent / "state.json")
    assert state["phase"] == "COMPLETE" and state["transaction_committed"]
    after = data.capture(setup[1])
    assert before["counts"] == after["counts"] and before["identity_hash"] == after["identity_hash"]
    assert all(
        before["table_hashes"][t] == after["table_hashes"][t]
        for t in before["table_hashes"]
        if t != "listings"
    )
    proof = shared.unseal(setup[3].parent / "rehearsal.json")
    direct = [d for d in proof["listing_diff"] if d["field"] in engine.FIELDS.values()]
    assert len(direct) == 73
    assert sum(d["field"] == "has_parking" for d in direct) == 33
    with data.readonly(setup[1]) as c:
        new = {r["id"]: r for r in data.rows(c, "listings")}
    assert old[74] == new[74]
    assert all(old[i]["parking_description"] == new[i]["parking_description"] for i in old)
    assert all(new[i]["condition"] == "developer_standard" for i in range(47, 74))
    assert all(d["listing_id"] != 74 for d in proof["listing_diff"])
    assert not (setup[0] / ".maintenance/active").exists()
    assert all(name != shared.ops.SPECS[-1].name for _, name in setup[4].mutations)


def test_preview_has_no_db_or_task_mutation(setup):
    before = data.capture(setup[1])
    value = runner.preview(
        setup[0], setup[1], setup[2], engine.REVIEW_SHA256, revision_reader=lambda _: "test"
    )
    assert value["approved_count"] == 73 and value["field_counts"] == engine.COUNTS
    assert data.capture(setup[1]) == before and not setup[4].mutations
    assert not (setup[0] / ".maintenance").exists()


@pytest.mark.parametrize("phase", [*runner.PHASES[1:-1], "after_commit", "inside_transaction"])
def test_crash_resume_preserves_one_session(setup, phase):
    def fault(value):
        if value == phase:
            raise Crash()

    with pytest.raises(Crash):
        operation(setup, fault=fault).run(execute=True)
    state = shared.unseal(setup[3].parent / "state.json")
    session_id = state["session_id"]
    operation(setup).run(execute=True, resume=True)
    resumed = shared.unseal(setup[3].parent / "state.json")
    assert resumed["phase"] == "COMPLETE"
    if session_id:
        assert resumed["session_id"] == session_id


@pytest.mark.parametrize(
    "trigger",
    [
        "CREATE TRIGGER failure BEFORE UPDATE OF has_parking ON listings WHEN NEW.id=2 "
        "BEGIN SELECT RAISE(IGNORE); END",
        "CREATE TRIGGER failure AFTER UPDATE OF has_parking ON listings "
        "BEGIN INSERT INTO synthetic(value) VALUES(1); END",
    ],
)
def test_rowcount_or_side_effect_rolls_back_all_73(setup, trigger):
    mutate(setup[1], trigger)
    entries, derived, _ = prepared(setup)
    before = data.capture(setup[1])
    with pytest.raises(data.Stop, match="guard failed|side effects"):
        engine.correction_engine(setup[1], entries, derived, before)
    assert data.capture(setup[1]) == before


def test_inside_transaction_failure_rolls_back(setup):
    entries, derived, _ = prepared(setup)
    before = data.capture(setup[1])

    def fault(value):
        if value == "inside_transaction":
            raise Crash()

    with pytest.raises(Crash):
        engine.correction_engine(setup[1], entries, derived, before, fault=fault)
    assert data.capture(setup[1]) == before


def test_rehearsal_and_apply_same_engine(setup, tmp_path):
    entries, derived, _ = prepared(setup)
    before = data.capture(setup[1])
    copy_path = tmp_path / "rehearsal.db"
    data.backup(setup[1], copy_path)
    rehearsal = engine.correction_engine(copy_path, entries, derived, before)
    result = engine.correction_engine(setup[1], entries, derived, before, rehearsal["snapshot"])
    assert rehearsal == result


def test_surviving_worker_safe_stop_no_write_or_terminate(setup):
    setup[4].keep_children = True
    before = data.capture(setup[1])
    with pytest.raises(data.Stop, match="entry blocked"):
        operation(setup).run(execute=True)
    assert data.capture(setup[1]) == before and (setup[0] / ".maintenance/active").exists()
    assert all(action != "terminate" for action, _ in setup[4].mutations)


def test_post_commit_failure_retains_barrier(setup):
    def fault(value):
        if value == "ENRICHMENT_APPLIED":
            mutate(setup[1], "INSERT INTO synthetic(value) VALUES(1)")

    with pytest.raises(data.Stop, match="Post-write audit"):
        operation(setup, fault=fault).run(execute=True)
    assert (setup[0] / ".maintenance/active").exists()
    assert shared.unseal(setup[3].parent / "state.json")["phase"] == "POST_WRITE_ATTENTION_REQUIRED"
    with pytest.raises(data.Stop):
        operation(setup).run(execute=True, resume=True)


def test_drift_after_rehearsal_aborts_before_transaction(setup):
    def fault(value):
        if value == "REHEARSAL_PASSED":
            mutate(setup[1], "UPDATE listings SET condition='modern' WHERE id=47")

    with pytest.raises(data.Stop, match="drift|Transaction state uncertain"):
        operation(setup, fault=fault).run(execute=True)
    with data.readonly(setup[1]) as c:
        assert c.execute("SELECT has_parking FROM listings WHERE id=1").fetchone()[0] is None
    assert (setup[0] / ".maintenance/active").exists()


def test_derived_scope_cannot_include_unapproved_listing(setup):
    entries, derived, _ = prepared(setup)
    bad = copy.deepcopy(derived[0])
    bad["listing_id"] = 74
    before = data.capture(setup[1])
    with pytest.raises(data.Stop, match="uncorrected"):
        engine.correction_engine(setup[1], entries, [bad], before)
    assert data.capture(setup[1]) == before
