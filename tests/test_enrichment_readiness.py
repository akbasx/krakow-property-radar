"""Synthetic corpus and read-only proofs; no runtime/production dependencies."""

import hashlib
import json
import socket
import sqlite3
from pathlib import Path

import pytest

from app.enrichment_readiness.analysis import analyze, evaluate, read_only_database, render_markdown
from app.enrichment_readiness.local_files import PARSERS, load_manifest
from app.enrichment_readiness.rules import extract
from app.monitoring.enrichment_readiness import main


def row(**changes):
    return {
        "id": 1,
        "source": "otodom",
        "source_listing_id": "IDtest",
        "title": "Test offer",
        "description": None,
        "parking_description": None,
        "has_parking": None,
        "construction_year": None,
        "condition": None,
        **changes,
    }


def candidate(text, field, **changes):
    facts = [e.to_dict() for e in extract(text, "stored.description", 2026)[field]]
    return evaluate(row(**changes), field, facts, [])


@pytest.mark.parametrize(
    "text,value",
    [
        ("Parking w cenie", True),
        ("Miejsce parkingowe: tak", True),
        ("Do mieszkania przynależy miejsce postojowe", True),
        ("Mieszkanie z garażem", True),
        ("Garaż w cenie", True),
        ("Prywatne miejsce parkingowe", True),
        ("Miejsce parkingowe dodatkowo płatne", True),
        ("Obowiązkowy zakup miejsca postojowego w garażu podziemnym", True),
        ("Parking available for purchase", True),
        ("Brak miejsca parkingowego", False),
        ("Bez przynależnego miejsca postojowego", False),
        ("Parking: nie", False),
        ("No private parking", False),
    ],
)
def test_explicit_parking(text, value):
    c = candidate(text, "parking")
    assert c["disposition"] == "PROPOSE"
    assert c["proposed_value"] is value
    assert c["confidence"] == "HIGH"
    assert c["evidence_summary"] and c["extraction_rule"]


@pytest.mark.parametrize(
    "text",
    [
        "parking nearby",
        "street parking",
        "public parking",
        "Parking w pobliżu",
        "Ogólnodostępny parking",
        "Parking przy ulicy",
        "W okolicy garaże",
        "Infrastruktura: parking w cenie",
        "Miejsce parkingowe w garażu",
        "Możliwość wynajmu miejsca parkingowego",
        "Garaż: nie",
        "Dom bez garażu",
        "Nie ma prywatnego miejsca parkingowego",
        "Parking",
        "Nie parking w cenie",
        "Planowany parking w cenie",
        "Mieszkanie z publicznym parkingiem",
        "Pilot garażowy w cenie",
        "Hala garażowa w cenie",
        "Czy parking w cenie?",
        "Parking included?",
        "Może parking w cenie",
        "Jeśli brak parkingu",
        "Gdyby garaż w cenie",
    ],
)
def test_parking_traps(text):
    c = candidate(text, "parking")
    assert c["disposition"] == "AMBIGUOUS"
    assert c["proposed_value"] is None


def test_parking_types_and_payment_are_evidence_metadata():
    c = candidate("Obowiązkowy zakup miejsca postojowego w garażu podziemnym", "parking")
    assert c["evidence"][0]["details"] == {
        "parking_type": "underground",
        "payment": "mandatory_extra_purchase",
    }
    c = candidate("Prywatne miejsce parkingowe naziemne w cenie", "parking")
    assert c["evidence"][0]["details"]["parking_type"] == "outdoor"
    assert c["evidence"][0]["details"]["payment"] == "included"
    c = candidate("Istnieje możliwość zakupu garażu w cenie 100 000 zł", "parking")
    assert c["evidence"][0]["details"]["payment"] == "quoted_price"


@pytest.mark.parametrize(
    "text,value",
    [
        ("Rok budowy: 2018", 2018),
        ("Wybudowany w 2015 roku", 2015),
        ("Budynek z 1998 roku", 1998),
        ("Year built: 2000", 2000),
        ("Built in 2009", 2009),
        ("Rok budowy: 1850", 1850),
        ("Rok budowy: 2026", 2026),
        ("Rok budowy: 2000. Remont w 2025", 2000),
    ],
)
def test_completed_year(text, value):
    c = candidate(text, "year")
    assert c["disposition"] == "PROPOSE"
    assert c["proposed_value"] == value


@pytest.mark.parametrize(
    "text",
    [
        "Rok budowy: 2027",
        "Planowany rok budowy: 2025",
        "Termin oddania: 2028",
        "Oddanie do użytku w 2027",
        "Rok oddania: 2020",
        "Delivery year: 2027",
        "Remont w 2020",
        "Rok remontu: 2019",
        "Renovated in 2010",
        "Modernizacja w 2015",
        "Termomodernizacja 2019",
        "Rok budowy: 1700",
        "Rok budowy: 9999",
        "Rok budowy: 20x8",
        "Rok budowy: 20180",
        "Rok budowy: 2020/2021",
        "Nie wybudowany w 2018",
        "Rok budowy: 2010 lub 2011",
        "Built in 2010 or 2011",
        "Wybudowany w 2010?",
    ],
)
def test_year_traps(text):
    c = candidate(text, "year")
    assert c["disposition"] == "AMBIGUOUS"
    assert c["proposed_value"] is None


def test_future_delivery_explicit_metadata():
    e = candidate("Termin oddania: 2028", "year")["evidence"][0]
    assert e["value"] == 2028 and e["details"]["planned"] and e["details"]["future"]
    assert e["details"]["year_kind"] == "delivery"
    assert e["details"]["target"] is None


@pytest.mark.parametrize(
    "text,value",
    [
        ("Stan deweloperski", "developer_standard"),
        ("Mieszkanie w stanie developerskim", "developer_standard"),
        ("Nowe mieszkanie do wykończenia", "developer_standard"),
        ("Mieszkanie po generalnym remoncie", "fully_renovated"),
        ("Mieszkanie wyremontowane", "fully_renovated"),
        ("Do remontu", "needs_renovation"),
        ("Wymaga remontu", "needs_renovation"),
        ("Mieszkanie: wysoki standard", "modern"),
        ("Developer standard", "developer_standard"),
        ("Apartment fully renovated", "fully_renovated"),
        ("Needs renovation", "needs_renovation"),
        ("Apartment modern interior", "modern"),
    ],
)
def test_explicit_condition(text, value):
    c = candidate(text, "condition")
    assert c["disposition"] == "PROPOSE"
    assert c["proposed_value"] == value


@pytest.mark.parametrize(
    "text",
    [
        "New build",
        "Gotowe do zamieszkania",
        "Bardzo dobry stan",
        "Stan surowy zamknięty",
        "Wysoki standard",
        "Po generalnym remoncie",
        "Nowe mieszkanie",
        "Rynek pierwotny",
        "Nie wymaga remontu",
        "Nie jest po remoncie",
        "Po remoncie będzie gotowe do zamieszkania",
        "Łazienka po remoncie",
        "Budynek po generalnym remoncie",
        "Dach wyremontowany",
        "Poddasze do adaptacji",
        "Strych do adaptacji",
        "Balkon po remoncie",
        "Stan deweloperski?",
        "Mieszkanie po remoncie lub w stanie deweloperskim",
        "Planned fully renovated interior",
    ],
)
def test_condition_traps(text):
    assert candidate(text, "condition")["disposition"] == "AMBIGUOUS"


@pytest.mark.parametrize(
    "text,field",
    [
        ("Parking w cenie. Brak miejsca postojowego", "parking"),
        ("Rok budowy: 2010. Wybudowany w 2011", "year"),
        ("Stan deweloperski. Mieszkanie po remoncie", "condition"),
        ("Mieszkanie po generalnym remoncie. Do remontu", "condition"),
    ],
)
def test_disagreeing_evidence_never_picks_first_match(text, field):
    c = candidate(text, field)
    assert c["disposition"] == "CONFLICT"
    assert c["proposed_value"] is None and c["conflicting_evidence"]


def test_conflicting_parking_payment_even_when_both_imply_available():
    c = candidate("Parking w cenie. Obowiązkowy zakup miejsca postojowego", "parking")
    assert c["disposition"] == "CONFLICT" and c["proposed_value"] is None


def test_structured_and_prose_evidence_conflict_and_weak_contrary_evidence():
    c = candidate("Miejsce parkingowe: nie. Garaż w cenie", "parking")
    assert c["disposition"] == "CONFLICT"
    c = candidate("Rok budowy: 2010. Planowany rok budowy: 2011", "year")
    assert c["disposition"] == "AMBIGUOUS"


@pytest.mark.parametrize(
    "field,value,text",
    [
        ("parking", False, "Parking w cenie"),
        ("year", 2019, "Rok budowy: 2010"),
        ("condition", "new", "Stan deweloperski"),
    ],
)
def test_existing_fact_conflicts_reported_never_replaced(field, value, text):
    column = {"parking": "has_parking", "year": "construction_year", "condition": "condition"}[
        field
    ]
    c = candidate(text, field, **{column: value})
    assert c["disposition"] == "CONFLICT" and c["proposed_value"] is None


def test_known_false_legacy_new_and_missing_description():
    assert candidate("", "parking", has_parking=False)["disposition"] == "ALREADY_KNOWN"
    assert candidate("", "condition", condition="new")["disposition"] == "ALREADY_KNOWN"
    assert candidate(None, "year")["disposition"] == "NO_EVIDENCE"
    assert (
        candidate("Stan deweloperski", "condition", condition="unknown")["disposition"] == "PROPOSE"
    )


def create_db(path, rows=None, *, wal=False):
    con = sqlite3.connect(path)
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
        CREATE TABLE listings (
            id INTEGER PRIMARY KEY, source TEXT, source_listing_id TEXT, title TEXT,
            description TEXT, parking_description TEXT, has_parking INTEGER,
            construction_year INTEGER, condition TEXT
        );
        CREATE TABLE manual_listing_enrichments (
            listing_id INTEGER, parking_status TEXT, construction_year INTEGER, condition TEXT
        );
        CREATE TABLE property_cluster_members (cluster_id INTEGER, listing_id INTEGER);
    """)
    for table in (
        "events",
        "price_history",
        "notification_outbox",
        "recommendations",
        "buyer_decisions",
        "buyer_property_followups",
        "backfill_receipts",
    ):
        con.execute(f"CREATE TABLE {table} (id INTEGER, payload TEXT)")
        con.execute(f"INSERT INTO {table} VALUES (1, 'sentinel')")
    columns = tuple(row())
    for r in rows or [row(description="Parking w cenie. Rok budowy: 2018. Stan deweloperski")]:
        con.execute(
            f"INSERT INTO listings ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})",
            [r[c] for c in columns],
        )
    con.commit()
    return con


@pytest.mark.parametrize("status", ["confirmed", "not_available", "unknown", "corrupt"])
def test_manual_overrides_even_unknown_are_protected(tmp_path, status):
    db = tmp_path / "manual.db"
    con = create_db(db)
    con.execute("INSERT INTO manual_listing_enrichments VALUES (1, ?, 2010, 'modern')", (status,))
    con.commit()
    con.close()
    candidates = analyze(db, as_of_year=2026)["candidates"]
    assert all(c["disposition"] == "MANUAL_OVERRIDE_BLOCKED" for c in candidates)
    assert all(c["proposed_value"] is None for c in candidates)
    assert all(c["manual_overrides"] for c in candidates)
    assert any(c["conflicting_evidence"] for c in candidates)


def test_cluster_manual_protection_survives_source_and_id_filter(tmp_path):
    db = tmp_path / "cluster.db"
    con = create_db(
        db,
        [row(), row(id=2, source="gratka", source_listing_id="123", description="Parking w cenie")],
    )
    con.executemany("INSERT INTO property_cluster_members VALUES (1, ?)", [(1,), (2,)])
    con.execute("INSERT INTO manual_listing_enrichments VALUES (1, 'not_available', NULL, NULL)")
    con.commit()
    con.close()
    report = analyze(db, as_of_year=2026, source="gratka", listing_ids={2}, fields=("parking",))
    c = report["candidates"][0]
    assert c["disposition"] == "MANUAL_OVERRIDE_BLOCKED"
    assert c["manual_overrides"][0]["listing_id"] == 1
    assert c["conflicting_evidence"]


def test_readonly_byte_logical_and_all_side_effect_tables_unchanged(tmp_path, monkeypatch):
    db = tmp_path / "snapshot #with% special.db"
    con = create_db(db)
    before_dump = list(con.iterdump())
    con.close()
    before = db.read_bytes()
    files = sorted(p.name for p in tmp_path.iterdir())

    def forbid(*args, **kwargs):
        raise AssertionError("Network must not be used")

    monkeypatch.setattr(socket, "create_connection", forbid)
    report = analyze(db, as_of_year=2026)
    assert report["summary"]["proposals"] == {"parking": 1, "year": 1, "condition": 1}
    assert analyze(db, as_of_year=2026) == report
    assert db.read_bytes() == before
    with sqlite3.connect(db) as con:
        assert list(con.iterdump()) == before_dump
    assert sorted(p.name for p in tmp_path.iterdir()) == files


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE listings SET has_parking=1",
        "INSERT INTO events VALUES (2,'bad')",
        "DELETE FROM recommendations",
        "CREATE TABLE bad(id)",
        "DROP TABLE buyer_decisions",
        "PRAGMA query_only=OFF",
        "PRAGMA user_version=2",
        "VACUUM",
        "ATTACH DATABASE ':memory:' AS bad",
        "CREATE TEMP TABLE bad(id)",
    ],
)
def test_sqlite_write_guards(tmp_path, sql):
    db = tmp_path / "guard.db"
    create_db(db).close()
    with read_only_database(db) as con:
        assert con.execute("PRAGMA query_only").fetchone()[0] == 1
        with pytest.raises(sqlite3.DatabaseError):
            con.execute(sql)


def test_wal_snapshot_reads_committed_evidence_without_checkpoint_or_mutation(tmp_path):
    db = tmp_path / "wal.db"
    con = create_db(db, wal=True)
    try:
        con.execute("UPDATE listings SET has_parking=NULL, description='Parking w cenie'")
        con.commit()
        before = {p: p.read_bytes() for p in (db, Path(str(db) + "-wal"))}
        before_dump = list(con.iterdump())
        report = analyze(db, as_of_year=2026)
        assert report["summary"]["proposals"]["parking"] == 1
        assert all(p.read_bytes() == value for p, value in before.items())
        assert list(con.iterdump()) == before_dump
    finally:
        con.close()


def test_database_is_required_existing_file_and_cli_filters(tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        main(["--as-of-year", "2026"])
    assert error.value.code == 2
    missing = tmp_path / "missing.db"
    assert main(["--database", str(missing), "--as-of-year", "2026"]) == 2
    assert not missing.exists()
    db = tmp_path / "cli.db"
    create_db(db).close()
    capsys.readouterr()
    assert (
        main(
            [
                "--database",
                str(db),
                "--as-of-year",
                "2026",
                "--field",
                "parking",
                "--source",
                "otodom",
                "--listing-id",
                "1",
                "--format",
                "json",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert len(report["candidates"]) == 1 and report["candidates"][0]["field"] == "parking"
    assert "PROPOSE" in render_markdown(report)
    assert analyze(db, as_of_year=2026, listing_ids={999})["summary"]["evaluated_listings"] == 0


def manifest(tmp_path, entries):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"version": 1, "files": entries}), encoding="utf-8")
    return path


def test_local_listing_binding_provenance_html_excludes_navigation_and_scripts(tmp_path):
    db = tmp_path / "local.db"
    create_db(db, [row()]).close()
    html = tmp_path / "detail.html"
    html.write_text(
        "<script>Parking w cenie</script><nav>Parking w cenie</nav>"
        "<main><p>Stan deweloperski</p></main>",
        encoding="utf-8",
    )
    entry = {
        "kind": "listing_html",
        "source": "otodom",
        "source_listing_id": "IDtest",
        "listing_id": 1,
        "path": html.name,
    }
    report = analyze(db, as_of_year=2026, evidence_manifest=manifest(tmp_path, [entry]))
    by_field = {c["field"]: c for c in report["candidates"]}
    assert by_field["parking"]["disposition"] == "NO_EVIDENCE"
    e = by_field["condition"]["evidence"][0]
    assert e["details"]["sha256"] == hashlib.sha256(html.read_bytes()).hexdigest()
    assert e["details"]["file"] == str(html.resolve())
    entry["source_listing_id"] = "wrong"
    report = analyze(db, as_of_year=2026, evidence_manifest=manifest(tmp_path, [entry]))
    assert report["local_evidence_diagnostics"][0]["status"] == "INVALID"
    assert report["summary"]["dispositions"]["PROPOSE"] == 0


def test_invalid_bound_input_blocks_otherwise_valid_stored_proposal(tmp_path):
    db = tmp_path / "invalid.db"
    create_db(db).close()
    entry = {
        "kind": "listing_text",
        "source": "otodom",
        "source_listing_id": "IDtest",
        "listing_id": 1,
        "path": "absent.txt",
    }
    report = analyze(db, as_of_year=2026, evidence_manifest=manifest(tmp_path, [entry]))
    assert report["summary"]["dispositions"]["PROPOSE"] == 0
    assert report["summary"]["dispositions"]["AMBIGUOUS"] == 3


def test_detail_html_structured_values_across_inline_tags_and_dl(tmp_path):
    html = tmp_path / "detail.html"
    html.write_text(
        "<dl><dt>Rok budowy:</dt><dd>2018</dd></dl>"
        "<p>Stan <b>deweloperski</b></p><p>Miejsce parkingowe: <b>tak</b></p>",
        encoding="utf-8",
    )
    db = tmp_path / "detail.db"
    create_db(db, [row()]).close()
    entry = {
        "kind": "listing_html",
        "source": "otodom",
        "source_listing_id": "IDtest",
        "listing_id": 1,
        "path": html.name,
    }
    report = analyze(db, as_of_year=2026, evidence_manifest=manifest(tmp_path, [entry]))
    assert report["summary"]["proposals"] == {"parking": 1, "year": 1, "condition": 1}


def test_malformed_stored_field_remains_protected_and_json_serializable(tmp_path):
    db = tmp_path / "blob.db"
    create_db(db, [row(condition=b"corrupt", has_parking=5)]).close()
    report = analyze(db, as_of_year=2026)
    json.dumps(report)
    assert report["summary"]["dispositions"]["PROPOSE"] == 0


@pytest.mark.parametrize("source", ["otodom", "olx"])
def test_saved_otodom_olx_title_evidence_uses_existing_adapter(tmp_path, source):
    if source == "otodom":
        from tests.test_otodom_html_import import card, page

        identity = "IDabc123"
    else:
        from tests.test_olx_html_import import card, page

        identity = "1099343792"
    html = tmp_path / "results.html"
    html.write_text(page(card(title="Mieszkanie 3 pokoje z garażem")), encoding="utf-8")
    db = tmp_path / "snapshot.db"
    create_db(db, [row(source=source, source_listing_id=identity)]).close()
    entry = {"kind": "saved_results", "source": source, "path": html.name}
    report = analyze(db, as_of_year=2026, evidence_manifest=manifest(tmp_path, [entry]))
    assert report["local_evidence_diagnostics"][0]["matched_listings"] == 1
    # Intervening room counts do not change explicit attachment to this unit.
    assert report["summary"]["proposals"]["parking"] == 1
    html.write_text(page(card(title="Mieszkanie z garażem, 3 pokoje")), encoding="utf-8")
    report = analyze(db, as_of_year=2026, evidence_manifest=manifest(tmp_path, [entry]))
    assert report["summary"]["proposals"]["parking"] == 1


def test_reused_saved_structured_attributes_and_prose_can_disagree(tmp_path):
    db = tmp_path / "structured.db"
    create_db(
        db,
        [
            row(
                source="morizon",
                source_listing_id="mzn2048000002",
                description="Rok budowy: 2020. Brak miejsca parkingowego",
            )
        ],
    ).close()
    fixture = Path(__file__).parent / "fixtures" / "morizon_search_results.html"
    entry = {"kind": "saved_results", "source": "morizon", "path": str(fixture.resolve())}
    report = analyze(db, as_of_year=2026, evidence_manifest=manifest(tmp_path, [entry]))
    by_field = {c["field"]: c for c in report["candidates"]}
    assert by_field["year"]["disposition"] == "CONFLICT"
    assert by_field["parking"]["disposition"] == "CONFLICT"
    assert by_field["condition"]["proposed_value"] == "developer_standard"


def test_saved_duplicate_cards_cannot_hide_conflicting_title(tmp_path):
    from tests.test_otodom_html_import import card, page

    html = tmp_path / "duplicate.html"
    html.write_text(
        page(card(title="Mieszkanie z garażem"), card(title="Brak miejsca parkingowego")),
        encoding="utf-8",
    )
    db = tmp_path / "duplicate.db"
    create_db(db, [row(source_listing_id="IDabc123")]).close()
    entry = {"kind": "saved_results", "source": "otodom", "path": html.name}
    report = analyze(db, as_of_year=2026, evidence_manifest=manifest(tmp_path, [entry]))
    assert report["local_evidence_diagnostics"][0]["status"] == "INVALID"
    assert report["summary"]["dispositions"]["PROPOSE"] == 0


@pytest.mark.parametrize("entry", [None, {}, {"source": [], "listing_id": []}])
def test_malformed_manifest_entries_are_diagnostics(tmp_path, entry):
    evidence, diagnostics = load_manifest(manifest(tmp_path, [entry]), [row()], 2026)
    assert not evidence and diagnostics[0]["status"] == "INVALID"


@pytest.mark.parametrize(
    "source,fixture",
    [
        ("morizon", "morizon_search_results.html"),
        ("gratka", "gratka_search_results.html"),
        ("nieruchomosci_online", "nieruchomosci_online_apartments_results.html"),
        ("domiporta", "domiporta_apartments_results.html"),
    ],
)
def test_saved_results_reuses_source_specific_adapter_and_exact_identity(tmp_path, source, fixture):
    import importlib
    from datetime import UTC, datetime

    file = Path(__file__).parent / "fixtures" / fixture
    module, name = PARSERS[source]
    parser = getattr(importlib.import_module("app.inventory." + module), name)()
    parsed = parser.parse_file(file, observed_at=datetime(2026, 1, 1, tzinfo=UTC))
    assert parsed.seeds
    listing = parsed.seeds[0].listing
    rows = [row(source=source, source_listing_id=listing.source_listing_id)]
    entry = {"kind": "saved_results", "source": source, "path": str(file.resolve())}
    evidence, diagnostics = load_manifest(manifest(tmp_path, [entry]), rows, 2026)
    if parsed.duplicates:
        assert diagnostics[0]["status"] == "INVALID"
        assert not evidence
    else:
        assert diagnostics[0]["matched_listings"] == 1
        assert evidence[1]
        assert all(
            ref["source_listing_id"] == listing.source_listing_id for _, _, ref in evidence[1]
        )


@pytest.mark.parametrize("source", sorted(PARSERS))
def test_malformed_saved_source_data_is_reported_not_guessed(tmp_path, source):
    file = tmp_path / "broken.html"
    file.write_text("<div>Rok budowy: 2020. Parking w cenie</div>", encoding="utf-8")
    entry = {"kind": "saved_results", "source": source, "path": file.name}
    evidence, diagnostics = load_manifest(manifest(tmp_path, [entry]), [row(source=source)], 2026)
    assert not evidence
    assert diagnostics[0]["status"] == "INVALID" or diagnostics[0]["matched_listings"] == 0


def test_batch_loading_constant_query_count_and_order(tmp_path, monkeypatch):
    from app.enrichment_readiness import analysis

    db = tmp_path / "large.db"
    create_db(
        db,
        [
            row(id=i, source_listing_id=f"ID{i}", description="Parking w cenie")
            for i in range(5000, 0, -1)
        ],
    ).close()
    original = analysis.read_only_database
    statements = []
    from contextlib import contextmanager

    @contextmanager
    def traced(path):
        with original(path) as con:
            con.set_trace_callback(statements.append)
            yield con

    monkeypatch.setattr(analysis, "read_only_database", traced)
    report = analyze(db, as_of_year=2026)
    assert report["summary"]["evaluated_listings"] == 5000
    assert report["summary"]["proposals"]["parking"] == 5000
    assert len(statements) <= 6
    assert [(c["listing_id"], c["field"]) for c in report["candidates"]] == sorted(
        (c["listing_id"], c["field"]) for c in report["candidates"]
    )
