"""Real runner and maintenance session logic, synthetic tasks and disposable databases only."""

import copy
import json
import shutil
import sqlite3
import subprocess
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database.models import Base, ListingRecord
from scripts import headless_remediation as runner
from scripts import maintenance as ops
from scripts import maintenance_session as sessions
from scripts import remediation_data as data
from tests import test_maintenance_session as maintenance_tests
from tests.test_olx_html_import import card, page

TOOL = {"revision": "synthetic-tool", "code_hash": "synthetic-code"}


class Crash(BaseException):
    pass


@pytest.fixture
def setup(tmp_path, monkeypatch):
    for key in ("TELEGRAM_ALLOWED_USER_IDS", "TELEGRAM_PRIMARY_BUYER_ID", "TELEGRAM_BUYER_LABELS"):
        monkeypatch.delenv(key, raising=False)
    root = maintenance_tests.root.__wrapped__(tmp_path)
    (root / "config").mkdir()
    shutil.copyfile("config/search_profile.yaml", root / "config/search_profile.yaml")
    database = root / "data/property_radar.db"
    engine = create_engine(f"sqlite:///{database.as_posix()}")
    Base.metadata.create_all(engine)
    now = datetime.now(UTC).replace(tzinfo=None)
    with Session(engine) as session:
        for listing_id, source, identity, title, price, city, condition in [
            (
                1122,
                "olx",
                "1099343792",
                "Mieszkanie 3 pokoje w D\u0119bniki",
                7150,
                "Krak\u00f3w",
                None,
            ),
            (
                1205,
                "otodom",
                "test-house-a",
                "Dom | stan deweloperski",
                880000,
                "Krak\u00f3w",
                "new",
            ),
            (
                1294,
                "otodom",
                "test-house-b",
                "Nowy dom stan deweloperski",
                899000,
                "Krak\u00f3w",
                "new",
            ),
            (10, "gratka", "synthetic-city-a", "Dom z parkingiem", 700000, "Krakow", None),
            (11, "morizon", "synthetic-city-b", "Dom z parkingiem", 710000, "Krakow", None),
        ]:
            session.add(
                ListingRecord(
                    id=listing_id,
                    source=source,
                    source_listing_id=identity,
                    transaction_type="sale",
                    title=title,
                    url="https://www.olx.pl/d/oferta/mieszkanie-CID3-ID1coR10.html"
                    if source == "olx"
                    else f"https://example.invalid/{identity}",
                    property_type="apartment",
                    market_type="secondary",
                    price_pln=price,
                    area_m2=78.5,
                    rooms=3,
                    city=city,
                    condition=condition,
                    has_parking=True,
                    fetched_at=now,
                    first_seen_at=now,
                    last_seen_at=now,
                    opportunity_score=80,
                    opportunity_tier="HIGHLY_RECOMMENDED",
                    is_shortlisted=True,
                    scoring_reasons="[]",
                    scoring_cautions="[]",
                    inventory_origin="MONITORED",
                )
            )
        session.commit()
    engine.dispose()
    evidence = tmp_path / "olx-apartments.html"
    evidence.write_text(page(card(price="884 000 z\u0142")), encoding="utf-8")
    audit = tmp_path / "audit"
    manifest = runner.plan(
        root,
        database,
        audit,
        [evidence],
        revision_reader=lambda _: "production-revision",
        tool_reader=lambda: TOOL,
    )
    backend = maintenance_tests.Backend(root)
    backend.keep_children = False
    return root, database, manifest, backend


def operation(setup, **kwargs):
    root, _, manifest, backend = setup
    maintenance = runner.Maintenance(
        root,
        backend,
        timeout=0,
        gate=lambda *args, **kwargs: nullcontext(),
        database_probe=lambda: {"readable": True, "exclusive": False},
    )
    return runner.Runner(
        manifest,
        maintenance,
        revision_reader=lambda _: "production-revision",
        tool_reader=lambda: TOOL,
        health_seconds=0,
        **kwargs,
    )


def mutate(database, sql, args=()):
    with sqlite3.connect(database) as connection:
        connection.execute(sql, args)


def current_phase(manifest):
    return runner.unseal(manifest.parent / "state.json")["completed_phase"]


def test_successful_end_to_end_and_exact_task_restore(setup):
    root, database, manifest, backend = setup
    initial = data.capture(database)
    operation(setup).run(execute=True)
    state = runner.unseal(manifest.parent / "state.json")
    assert state["phase"] == "COMPLETE" and state["transaction_committed"]
    after = data.capture(database)
    assert initial["counts"] == after["counts"]
    assert initial["identity_hash"] == after["identity_hash"]
    for table in initial["table_hashes"]:
        if table != "listings":
            assert initial["table_hashes"][table] == after["table_hashes"][table]
    with data.readonly(database) as connection:
        assert (
            connection.execute("SELECT price_pln FROM listings WHERE id=1122").fetchone()[0]
            == 884000
        )
        assert (
            connection.execute(
                "SELECT count(*) FROM listings WHERE condition='developer_standard'"
            ).fetchone()[0]
            == 2
        )
        assert (
            connection.execute("SELECT count(*) FROM listings WHERE city='Krakow'").fetchone()[0]
            == 0
        )
    assert not (root / ".maintenance/active").exists()
    assert backend.task(ops.SPECS[0].name)["state"] == "Running"
    assert backend.task(ops.SPECS[1].name)["state"] == "Running"
    assert backend.task(ops.SPECS[2].name)["enabled"] is False
    assert all(op != "terminate" for op, _ in backend.mutations)
    assert all(name != ops.SPECS[-1].name for _, name in backend.mutations)
    assert (manifest.parent / "report.md").is_file()
    assert runner.unseal(manifest.parent / "backup.json")["sha256"] == data.file_hash(
        manifest.parent / "production-backup.db"
    )


def test_preview_writes_nothing_and_does_not_enter(setup):
    root, database, manifest, backend = setup
    before = {str(p): data.file_hash(p) for p in manifest.parent.iterdir() if p.is_file()}
    snapshot = data.capture(database)
    operation(setup).run()
    assert snapshot == data.capture(database)
    assert before == {str(p): data.file_hash(p) for p in manifest.parent.iterdir() if p.is_file()}
    assert backend.mutations == [] and not (root / ".maintenance").exists()


def ambiguous(backend):
    backend.value["processes"].append(
        dict(
            pid=990,
            parent_pid=991,
            created="90000",
            executable=r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            name="powershell.exe",
            command_line='powershell.exe -NoExit "`complex startup"',
        )
    )
    backend.value["processes"].append(
        dict(
            pid=991,
            parent_pid=0,
            created="100",
            executable=r"C:\VSCode\Code.exe",
            name="Code.exe",
            command_line="Code.exe",
        )
    )


def test_vscode_ambiguity_blocks_without_exemption_or_kill(setup):
    root, database, _, backend = setup
    before = data.capture(database)
    ambiguous(backend)
    with pytest.raises(data.Stop, match="Close VS Code"):
        operation(setup).run(execute=True)
    assert before == data.capture(database)
    assert backend.mutations == [] and not (root / ".maintenance").exists()


def test_new_ambiguity_between_preflight_and_entry_is_not_bypassed(setup):
    root, database, _, backend = setup
    before = data.capture(database)

    def fault(phase):
        if phase == "ENTER_PENDING":
            ambiguous(backend)

    with pytest.raises(data.Stop):
        operation(setup, fault=fault).run(execute=True)
    assert before == data.capture(database)
    assert not backend.mutations
    # The execute entry observation must refuse before barrier publication too.
    assert not (root / ".maintenance/active").exists()


@pytest.mark.parametrize("what", ["manifest", "receipt", "state"])
def test_hash_mismatch_refuses(setup, what):
    _, _, manifest, backend = setup
    name = {"manifest": "manifest.json", "receipt": "plan-receipt.json", "state": "state.json"}[
        what
    ]
    path = manifest.parent / name
    value = json.loads(path.read_text())
    value["sha256"] = "changed"
    path.write_text(json.dumps(value))
    with pytest.raises(data.Stop, match="hash mismatch"):
        operation(setup)
    assert not backend.mutations


def test_rehashed_manifest_still_fails_separate_receipt(setup):
    _, _, manifest, _ = setup
    value = runner.unseal(manifest)
    value["entries"][0]["new"] = "Something else"
    runner.seal(manifest, value)
    with pytest.raises(data.Stop, match="binding mismatch"):
        operation(setup)


def test_stale_plan_and_revision_change_stop_before_freeze(setup):
    root, _, manifest, backend = setup
    op = operation(setup)
    op.plan["generated_at"] = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    with pytest.raises(data.Stop, match="expired"):
        op.run(execute=True)
    assert not backend.mutations and not (root / ".maintenance").exists()
    op = operation(setup)
    op.revision_reader = lambda _: "different"
    with pytest.raises(data.Stop, match="revision changed"):
        op.run(execute=True)


def test_changed_candidate_and_new_city_alias_not_forced(setup):
    _, database, manifest, _ = setup
    mutate(database, "UPDATE listings SET price_pln=900000 WHERE id=1122")
    mutate(database, "UPDATE listings SET city='Krakow' WHERE id=1205")
    operation(setup).run(execute=True)
    final = runner.unseal(manifest.parent / "final-manifest.json")
    price = next(e for e in final["entries"] if e["listing_id"] == 1122)
    assert price["disposition"] == "SKIP_CHANGED"
    extra = next(e for e in final["entries"] if e["listing_id"] == 1205 and e["field"] == "city")
    assert extra["disposition"] == "DEFER_AMBIGUOUS"
    with data.readonly(database) as conn:
        assert conn.execute("SELECT price_pln FROM listings WHERE id=1122").fetchone()[0] == 900000


def test_candidate_changed_between_plan_and_freeze(setup):
    _, database, manifest, _ = setup

    def fault(phase):
        if phase == "SAFE_VERIFIED":
            mutate(database, "UPDATE listings SET condition='modern' WHERE id=1205")

    operation(setup, fault=fault).run(execute=True)
    final = runner.unseal(manifest.parent / "final-manifest.json")
    assert (
        next(e for e in final["entries"] if e["listing_id"] == 1205)["disposition"]
        == "SKIP_CHANGED"
    )


def test_already_correct_candidates_are_idempotent(setup):
    _, database, manifest, _ = setup
    mutate(database, "UPDATE listings SET price_pln=884000 WHERE id=1122")
    mutate(database, "UPDATE listings SET condition='developer_standard' WHERE id IN (1205,1294)")
    operation(setup).run(execute=True)
    final = runner.unseal(manifest.parent / "final-manifest.json")
    assert sum(e["disposition"] == "ALREADY_CORRECT" for e in final["entries"]) == 3


@pytest.mark.parametrize(
    "phase",
    [
        "MAINTENANCE_ENTERED",
        "BACKUP_VERIFIED",
        "REHEARSAL_PASSED",
        "TRANSACTION_PENDING",
        "CORRECTIONS_APPLIED",
        "POST_AUDIT_PASSED",
        "EXIT_COMPLETED",
    ],
)
def test_crash_at_durable_phase_resumes_without_second_session(setup, phase):
    root, _, manifest, backend = setup

    def fault(value):
        if value == phase:
            raise Crash()

    with pytest.raises(Crash):
        operation(setup, fault=fault).run(execute=True)
    old_id = runner.unseal(manifest.parent / "state.json")["session_id"]
    assert old_id
    before = backend.mutations.copy()
    with pytest.raises(data.Stop, match="use resume"):
        operation(setup).run(execute=True)
    assert backend.mutations == before
    operation(setup).run(execute=True, resume=True)
    state = runner.unseal(manifest.parent / "state.json")
    assert state["session_id"] == old_id and state["phase"] == "COMPLETE"
    assert sessions.SessionStore(root).archived(old_id)["phase"] == "closed"


def test_crash_in_task_mutation_captures_session_before_task_change(setup):
    root, _, manifest, backend = setup
    backend.crash_after = "disable"
    with pytest.raises(maintenance_tests.Crash):
        operation(setup).run(execute=True)
    state = runner.unseal(manifest.parent / "state.json")
    assert state["completed_phase"] == "ENTER_PENDING" and state["session_id"]
    assert (root / ".maintenance/active").exists()
    backend.crash_after = None
    operation(setup).run(execute=True, resume=True)
    assert current_phase(manifest) == "COMPLETE"


def test_crash_after_commit_before_progress_is_reconciled(setup):
    _, database, manifest, _ = setup

    def fault(value):
        if value == "after_commit":
            raise Crash()

    with pytest.raises(Crash):
        operation(setup, fault=fault).run(execute=True)
    assert current_phase(manifest) == "TRANSACTION_PENDING"
    expected = data.capture(database)
    operation(setup).run(execute=True, resume=True)
    assert data.capture(database) == expected
    assert runner.unseal(manifest.parent / "state.json")["commit_reconciled"]


def test_expected_old_failure_rolls_back_entire_transaction(setup):
    _, database, manifest, _ = setup
    with data.readonly(database) as connection:
        entries = data.proposals(connection, runner.unseal(manifest)["evidence_paths"])
    # Place a valid update before the deliberately incorrect old-value guard.
    price = next(e for e in entries if e["field"] == "price_pln")
    bad = next(e for e in entries if e["listing_id"] == 1205)
    mutate(database, "UPDATE listings SET condition='modern' WHERE id=1205")
    before = data.capture(database)
    with pytest.raises(data.Stop, match="old-value guard"):
        data.correction_engine(database, [price, bad], [], before)
    assert data.capture(database) == before


def test_inside_transaction_crash_leaves_original_database(setup):
    _, database, manifest, _ = setup
    before = data.capture(database)
    entries = runner.unseal(manifest)["entries"]

    def fault(value):
        if value == "inside_transaction":
            raise Crash()

    with pytest.raises(Crash):
        data.correction_engine(database, entries, [], before, fault=fault)
    assert data.capture(database) == before


def test_rehearsal_trigger_side_effect_stops_before_production_write(setup):
    root, database, manifest, _ = setup
    mutate(
        database,
        "CREATE TRIGGER surprise AFTER UPDATE OF price_pln ON listings "
        "BEGIN INSERT INTO synthetic(value) VALUES(1); END",
    )
    # Plan schema must match before starting, as if this schema were in the reviewed plan.
    plan = runner.unseal(manifest)
    plan["baseline"] = data.capture(database)
    runner.seal(manifest, plan)
    runner.seal(
        manifest.parent / "plan-receipt.json",
        {"operation_id": plan["operation_id"], "manifest_sha256": data.digest(plan)},
    )
    state = runner.unseal(manifest.parent / "state.json")
    state["manifest_sha256"] = data.digest(plan)
    runner.seal(manifest.parent / "state.json", state)
    before = data.capture(database)
    with pytest.raises(data.Stop, match="side effects"):
        operation(setup).run(execute=True)
    assert data.capture(database) == before and (root / ".maintenance/active").exists()
    assert current_phase(manifest) == "FROZEN_MANIFEST_VERIFIED"


def test_post_commit_failure_preserves_barrier_and_attention_state(setup):
    root, database, manifest, _ = setup

    def fault(phase):
        if phase == "CORRECTIONS_APPLIED":
            mutate(database, "INSERT INTO synthetic(value) VALUES(9)")

    with pytest.raises(data.Stop, match="Post-write audit"):
        operation(setup, fault=fault).run(execute=True)
    state = runner.unseal(manifest.parent / "state.json")
    assert state["phase"] == "POST_WRITE_ATTENTION_REQUIRED" and state["transaction_committed"]
    assert (root / ".maintenance/active").exists()
    with pytest.raises(data.Stop):
        operation(setup).run(execute=True, resume=True)
    assert (root / ".maintenance/active").exists()


def test_backup_failure_and_unrecorded_copy_fail_closed(setup, monkeypatch):
    root, database, manifest, _ = setup
    before = data.capture(database)

    def fail(*args):
        raise OSError("synthetic failure")

    monkeypatch.setattr(data, "backup", fail)
    with pytest.raises(data.Stop, match="Operation failed"):
        operation(setup).run(execute=True)
    assert (root / ".maintenance/active").exists() and data.capture(database) == before
    (manifest.parent / "production-backup.db").write_bytes(b"partial")
    with pytest.raises(data.Stop, match="Unrecorded backup"):
        operation(setup).run(execute=True, resume=True)


def test_existing_conflicting_session_never_adopted(setup):
    root, _, _, backend = setup
    maintenance_tests.enter(backend)
    mutations = backend.mutations.copy()
    with pytest.raises(data.Stop, match="conflicts"):
        operation(setup).run(execute=True)
    assert mutations == backend.mutations and (root / ".maintenance/active").exists()


def test_surviving_worker_not_safe_and_never_killed(setup):
    root, database, manifest, backend = setup
    backend.keep_children = True
    before = data.capture(database)
    with pytest.raises(data.Stop, match="entry blocked"):
        operation(setup).run(execute=True)
    assert data.capture(database) == before and (root / ".maintenance/active").exists()
    assert runner.unseal(manifest.parent / "state.json")["session_id"]
    assert all(op != "terminate" for op, _ in backend.mutations)


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO shared_buyer_migration(id,migrated_at) VALUES(1,'2026-01-01')",
        "UPDATE listings SET city='Elsewhere' WHERE id=11",
    ],
)
def test_shared_buyer_blocks_or_changed_alias_is_skipped(setup, sql):
    root, database, manifest, backend = setup
    mutate(database, sql)
    if "shared_buyer" in sql:
        with pytest.raises(data.Stop, match="Shared Buyer"):
            operation(setup).run(execute=True)
        assert backend.mutations == [] and not (root / ".maintenance").exists()
    else:
        operation(setup).run(execute=True)
        final = runner.unseal(manifest.parent / "final-manifest.json")
        assert (
            next(e for e in final["entries"] if e["listing_id"] == 11)["disposition"]
            == "SKIP_CHANGED"
        )


def test_manual_override_missing_evidence_and_zero_streets(setup):
    root, database, manifest, _ = setup
    mutate(
        database,
        "INSERT INTO manual_listing_enrichments(listing_id,condition,verified_at,updated_at) "
        "VALUES(1205,'modern','2026-01-01','2026-01-01')",
    )
    with data.readonly(database) as connection:
        entries = data.proposals(connection)
    assert (
        next(e for e in entries if e["listing_id"] == 1205)["disposition"]
        == "MANUAL_OVERRIDE_BLOCKED"
    )
    assert next(e for e in entries if e["listing_id"] == 1122)["disposition"] == "DEFER_NO_EVIDENCE"
    assert not any(e["field"] == "street" for e in entries)
    operation(setup).run(execute=True)
    assert not (root / ".maintenance/active").exists()
    final = runner.unseal(manifest.parent / "final-manifest.json")
    assert (
        next(e for e in final["entries"] if e["listing_id"] == 1205)["disposition"]
        == "SKIP_CHANGED"
    )


def test_daily_enabled_refuses_before_mutation(setup):
    root, _, _, backend = setup
    backend.task(ops.SPECS[-1].name).update(enabled=True, state="Ready")
    with pytest.raises(data.Stop, match="Daily Top Picks"):
        operation(setup).run(execute=True)
    assert not backend.mutations and not (root / ".maintenance").exists()


def test_sql_allowlist_rejects_identity_or_unapproved_enrichment(setup):
    _, database, manifest, _ = setup
    for field in ("source_listing_id", "construction_year", "street", "has_parking"):
        entry = copy.deepcopy(runner.unseal(manifest)["entries"][0])
        entry.update(field=field, new="unauthorized", disposition="APPLY")
        with pytest.raises(data.Stop, match="Unauthorized correction"):
            data.correction_engine(database, [entry], [], data.capture(database))


def test_wal_aware_backup_includes_committed_wal(setup):
    _, database, manifest, _ = setup
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("INSERT INTO synthetic(value) VALUES(31)")
        connection.commit()
        target = manifest.parent / "wal-test.db"
        backup = data.backup(database, target)
        assert backup["snapshot"] == data.capture(database)
        assert backup["sha256"] == data.file_hash(target)
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert data.capture(target)["counts"]["synthetic"] == 1
    assert backup["sha256"] == data.file_hash(target)


def test_cmd_launcher_behaviour_with_safe_fake_python(tmp_path):
    root = tmp_path / "fake production with spaces"
    (root / "scripts").mkdir(parents=True)
    (root / ".venv/Scripts").mkdir(parents=True)
    shutil.copyfile(
        "scripts/run-remediation-headless.cmd", root / "scripts/run-remediation-headless.cmd"
    )
    # A .cmd sentinel selected via a local copy of the launcher; never a real interpreter.
    target = root / ".venv/Scripts/python.cmd"
    target.write_text("@echo off\r\necho fake: %*\r\nexit /b 7\r\n")
    launcher = root / "scripts/run-remediation-headless.cmd"
    launcher.write_text(
        launcher.read_text()
        .replace("python.exe", "python.cmd")
        .replace('"%_radar_root%\\.venv', 'call "%_radar_root%\\.venv')
    )
    manifest = tmp_path / "audit with spaces/manifest.json"
    result = subprocess.run(
        f'cmd.exe /d /s /c ""{launcher}" "{manifest}""',
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 7 and "Headless runner exit code: 7" in result.stdout
    assert "--execute" not in result.stdout
    result = subprocess.run(
        f'cmd.exe /d /s /c ""{launcher}" "{manifest}" --execute"',
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 7 and "--execute" in result.stdout
    result = subprocess.run(
        f'cmd.exe /d /s /c ""{launcher}""', cwd=tmp_path, capture_output=True, text=True
    )
    assert result.returncode == 2


def test_no_network_delivery_or_bootstrap_imports_in_operator():
    text = Path(runner.__file__).read_text() + Path(data.__file__).read_text()
    for forbidden in (
        "initialize_database(",
        "run_shared_buyer_migration(",
        "TelegramClient(",
        "send_message(",
        "upsert_observation(",
        "requests.get(",
        "httpx.get(",
    ):
        assert forbidden not in text


def test_plan_is_readonly_and_does_not_inspect_or_mutate_tasks(setup, monkeypatch):
    root, database, manifest, backend = setup
    before = data.file_hash(database), data.capture(database)

    def forbidden_backend(*args):
        raise AssertionError("PLAN must not initialize a machine backend")

    monkeypatch.setattr(ops, "WindowsBackend", forbidden_backend)
    other = runner.plan(
        root,
        database,
        manifest.parent.parent / "second-plan",
        revision_reader=lambda _: "production-revision",
        tool_reader=lambda: TOOL,
    )
    assert runner.unseal(other)["baseline"] == before[1]
    assert (data.file_hash(database), data.capture(database)) == before
    assert backend.mutations == []


def test_strict_verify_not_safe_stops_before_backup(setup):
    root, database, manifest, _ = setup
    before = data.capture(database)
    op = operation(setup)
    original = op.maintenance.call

    def not_safe(command, **kwargs):
        result, code = original(command, **kwargs)
        if command == "verify":
            result["safe_for_db_maintenance"] = False
            code = 2
        return result, code

    op.maintenance.call = not_safe
    with pytest.raises(data.Stop, match="NOT SAFE"):
        op.run(execute=True)
    assert data.capture(database) == before
    assert (root / ".maintenance/active").exists()
    assert not (manifest.parent / "production-backup.db").exists()


def test_crash_before_session_id_capture_never_adopts_unknown_session(setup, monkeypatch):
    root, database, manifest, backend = setup
    original = sessions.SessionStore.publish

    def publish_then_crash(store, value):
        original(store, value)
        raise Crash()

    monkeypatch.setattr(sessions.SessionStore, "publish", publish_then_crash)
    before = data.capture(database)
    with pytest.raises(Crash):
        operation(setup).run(execute=True)
    assert runner.unseal(manifest.parent / "state.json")["session_id"] is None
    mutations = backend.mutations.copy()
    with pytest.raises(data.Stop):
        operation(setup).run(execute=True, resume=True)
    assert mutations == backend.mutations and data.capture(database) == before
    assert (root / ".maintenance/active").exists()


def test_crash_between_recorded_backup_and_phase_can_resume(setup):
    _, _, manifest, _ = setup
    op = operation(setup)
    original = op.artifact

    def crash_on_backup(name, payload):
        value = original(name, payload)
        if name == "backup":
            raise Crash()
        return value

    op.artifact = crash_on_backup
    with pytest.raises(Crash):
        op.run(execute=True)
    assert current_phase(manifest) == "SAFE_VERIFIED"
    operation(setup).run(execute=True, resume=True)
    assert current_phase(manifest) == "COMPLETE"


def test_backup_tampering_blocks_resume(setup):
    root, database, manifest, _ = setup

    def crash(phase):
        if phase == "BACKUP_VERIFIED":
            raise Crash()

    with pytest.raises(Crash):
        operation(setup, fault=crash).run(execute=True)
    mutate(manifest.parent / "production-backup.db", "INSERT INTO synthetic(value) VALUES(8)")
    before = data.capture(database)
    with pytest.raises(data.Stop, match="backup missing or changed"):
        operation(setup).run(execute=True, resume=True)
    assert data.capture(database) == before and (root / ".maintenance/active").exists()


def test_interrupted_exit_restores_exact_original_policy(setup):
    root, database, manifest, backend = setup
    op = operation(setup)
    original = op.maintenance.call

    def crash_during_exit(command, **kwargs):
        if command == "exit" and kwargs.get("execute"):
            backend.crash_after = "enable"
        return original(command, **kwargs)

    op.maintenance.call = crash_during_exit
    with pytest.raises(maintenance_tests.Crash):
        op.run(execute=True)
    assert current_phase(manifest) == "EXIT_PENDING"
    before = data.capture(database)
    backend.crash_after = None
    operation(setup).run(execute=True, resume=True)
    assert not (root / ".maintenance/active").exists()
    assert data.capture(database) == before
    assert [t["enabled"] for t in backend.value["tasks"]] == [True, True, False]


def test_health_reversion_and_crash_loop_do_not_report_complete(setup):
    _, database, manifest, backend = setup

    def revert(phase):
        if phase == "EXIT_COMPLETED":
            mutate(database, "UPDATE listings SET price_pln=7150 WHERE id=1122")

    with pytest.raises(data.Stop, match="reverted"):
        operation(setup, fault=revert).run(execute=True)
    assert current_phase(manifest) == "EXIT_COMPLETED"
    mutate(database, "UPDATE listings SET price_pln=884000 WHERE id=1122")

    def restart(seconds):
        for process in backend.value["processes"]:
            if "control_runner" in process["command_line"]:
                process["created"] = str(int(process["created"]) + 1)

    with pytest.raises(data.Stop, match="worker changed"):
        operation(setup, sleep=restart).run(execute=True, resume=True)


def test_new_runtime_db_lock_marker_refuses_health(setup):
    root, _, manifest, _ = setup
    (root / "logs").mkdir()
    log = root / "logs/property_radar.log"
    log.write_text("healthy startup\n")

    def lock_loop(phase):
        if phase == "EXIT_COMPLETED":
            with log.open("a") as stream:
                stream.write("database is locked\n")

    with pytest.raises(data.Stop, match="Runtime error"):
        operation(setup, fault=lock_loop).run(execute=True)
    assert current_phase(manifest) == "EXIT_COMPLETED"


def test_different_maintenance_session_on_resume_is_refused(setup):
    root, _, manifest, backend = setup

    def crash(phase):
        if phase == "MAINTENANCE_ENTERED":
            raise Crash()

    with pytest.raises(Crash):
        operation(setup, fault=crash).run(execute=True)
    store = sessions.SessionStore(root)
    session, _, _ = store.read()
    session["session_id"] = "12345678-1234-1234-1234-123456789012"
    store.save(session)
    mutations = backend.mutations.copy()
    with pytest.raises(data.Stop, match="Conflicting"):
        operation(setup).run(execute=True, resume=True)
    assert mutations == backend.mutations


def test_changed_local_evidence_defers_olx_price(setup):
    _, database, manifest, _ = setup
    path = Path(runner.unseal(manifest)["evidence_paths"][0])
    path.write_text(page(card(price="899 000 z\u0142")), encoding="utf-8")
    operation(setup).run(execute=True)
    with data.readonly(database) as connection:
        assert (
            connection.execute("SELECT price_pln FROM listings WHERE id=1122").fetchone()[0] == 7150
        )


def test_idle_and_disabled_task_policy_preserved(setup):
    root, _, manifest, backend = setup
    backend.value["processes"] = []
    backend.task(ops.SPECS[0].name).update(state="Ready")
    backend.task(ops.SPECS[1].name).update(enabled=False, state="Disabled")
    operation(setup).run(execute=True)
    assert [t["enabled"] for t in backend.value["tasks"]] == [True, False, False]
    assert not any(action == "start" for action, _ in backend.mutations)
    assert not (root / ".maintenance/active").exists()
    assert current_phase(manifest) == "COMPLETE"


def test_vscode_without_terminal_also_refuses_headless_mutation(setup):
    root, _, _, backend = setup
    backend.value["processes"].append(
        dict(
            pid=900,
            parent_pid=0,
            created="100",
            name="Code.exe",
            executable=r"C:\Synthetic\Code.exe",
            command_line="Code.exe",
        )
    )
    with pytest.raises(data.Stop, match="Close VS Code"):
        operation(setup).run(execute=True)
    assert not backend.mutations and not (root / ".maintenance").exists()


def test_alias_only_corrections_do_not_refresh_scores(setup):
    _, _, manifest, _ = setup
    operation(setup).run(execute=True)
    proof = runner.unseal(manifest.parent / "rehearsal.json")
    assert all(
        change["field"] == "city"
        for change in proof["listing_diff"]
        if change["listing_id"] in {10, 11}
    )


@pytest.mark.skipif(shutil.which("cmd.exe") is None, reason="Windows named mutex required")
def test_recursive_real_control_mutex_with_synthetic_backend(setup):
    root, _, manifest, _ = setup
    op = operation(setup)
    op.maintenance.options["gate"] = sessions.windows_gate
    # Real root-specific mutexes for a disposable root, never the production root.
    with sessions.windows_gate(root, control=True):
        op.run(execute=True)
    assert current_phase(manifest) == "COMPLETE"


def test_resume_complete_requires_current_runtime_health(setup):
    _, database, _, backend = setup
    operation(setup).run(execute=True)
    backend.task(ops.SPECS[1].name).update(enabled=False, state="Disabled")
    before = data.capture(database), backend.mutations.copy()
    with pytest.raises(data.Stop, match="no longer healthy"):
        operation(setup).run(execute=True, resume=True)
    assert (data.capture(database), backend.mutations) == before


def test_mismatched_backend_root_is_rejected(setup):
    op = operation(setup)
    op.maintenance.root = op.root.parent / "different-root"
    with pytest.raises(data.Stop, match="backend root differs"):
        runner.Runner(
            setup[2],
            op.maintenance,
            revision_reader=lambda _: "production-revision",
            tool_reader=lambda: TOOL,
        )


def test_backup_retry_deadline_is_bounded_and_preserves_partial_evidence(setup):
    _, database, manifest, _ = setup
    ticks = iter([0, 61])
    target = manifest.parent / "deadline-copy.db"
    with pytest.raises(data.Stop, match="deadline exceeded"):
        data.backup(database, target, monotonic=lambda: next(ticks))
    assert target.exists()
    assert data.capture(database)["counts"]["listings"] == 5


def test_noop_pending_transaction_is_committed_instead_of_guessed(setup):
    _, database, manifest, _ = setup
    mutate(database, "UPDATE listings SET price_pln=884000 WHERE id=1122")
    mutate(database, "UPDATE listings SET condition='developer_standard' WHERE id IN (1205,1294)")
    mutate(database, "UPDATE listings SET city='Krak\u00f3w' WHERE city='Krakow'")

    def crash(phase):
        if phase == "TRANSACTION_PENDING":
            raise Crash()

    with pytest.raises(Crash):
        operation(setup, fault=crash).run(execute=True)
    assert data.capture(database) == runner.unseal(manifest.parent / "rehearsal.json")["snapshot"]
    commits = []
    operation(setup, fault=lambda phase: commits.append(phase)).run(execute=True, resume=True)
    assert "after_commit" in commits
    state = runner.unseal(manifest.parent / "state.json")
    assert state["transaction_committed"] and not state.get("commit_reconciled")
