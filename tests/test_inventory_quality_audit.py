"""Synthetic offline audit cases, including immutability and namespace false positives."""

import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from app.monitoring.inventory_quality_audit import (
    audit_database,
    coverage,
    inspect_rows,
    main,
    street_flags,
)


def listing(**changes):
    return dict(
        {
            "id": 1,
            "source": "otodom",
            "source_listing_id": "IDabc123",
            "url": "https://www.otodom.pl/pl/oferta/synthetic-unit-IDabc123",
            "title": "Synthetic property",
            "property_type": "apartment",
            "transaction_type": "sale",
            "market_type": "unknown",
            "city": "Kraków",
            "street": None,
            "price_pln": 700000,
            "area_m2": 70.0,
            "rooms": 3,
            "construction_year": None,
            "condition": None,
            "has_parking": None,
            "inventory_origin": "SEEDED",
            "opportunity_score": 30,
            "opportunity_tier": "NORMAL",
            "is_shortlisted": 0,
        },
        **changes,
    )


def categories(row):
    return {f["category"] for f in inspect_rows([row], as_of_year=2026)}


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "inventory.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute(
            "CREATE TABLE listings (id INTEGER PRIMARY KEY, source TEXT, "
            "source_listing_id TEXT, url TEXT, title TEXT, property_type TEXT, "
            "transaction_type TEXT, market_type TEXT, city TEXT, street TEXT, "
            "price_pln INTEGER, area_m2 REAL, rooms INTEGER, construction_year INTEGER, "
            "condition TEXT, has_parking BOOLEAN, inventory_origin TEXT, "
            "opportunity_score INTEGER, opportunity_tier TEXT, is_shortlisted BOOLEAN)"
        )
        for row in [
            listing(),
            listing(
                id=2,
                source_listing_id="IDdef456",
                inventory_origin="MONITORED",
                url="https://www.otodom.pl/pl/oferta/example-IDdef456",
                has_parking=0,
                condition="unknown",
            ),
        ]:
            names = ",".join(row)
            values = ",".join("?" for _ in row)
            db.execute(f"INSERT INTO listings ({names}) VALUES ({values})", tuple(row.values()))
        db.commit()
    return path


def test_missing_unknown_and_false_are_distinct():
    result = coverage(
        [
            listing(has_parking=None, condition=None),
            listing(has_parking=0, condition="unknown"),
            listing(has_parking=1, condition="modern"),
        ],
        ["has_parking", "condition"],
    )
    assert result["has_parking"] == {
        "missing": 1,
        "unknown_explicit": 0,
        "known": 2,
        "coverage_percent": 66.67,
        "true": 1,
        "false": 1,
        "invalid": 0,
        "unknown_total": 1,
    }
    assert result["condition"]["missing"] == 1
    assert result["condition"]["unknown_explicit"] == 1
    assert result["condition"]["coverage_percent"] == 33.33
    blank = coverage([listing(has_parking="")], ["has_parking"])["has_parking"]
    assert blank["missing"] == 1
    assert blank["known"] == 0
    assert blank["coverage_percent"] == 0
    invalid = coverage([listing(has_parking="UNKNOWN")], ["has_parking"])["has_parking"]
    assert invalid["invalid"] == 1
    assert invalid["known"] == 0


@pytest.mark.parametrize("field,value", [("price_pln", 0), ("area_m2", -1), ("rooms", 0)])
def test_invalid_dimensions(field, value):
    assert "invalid_" + field in categories(listing(**{field: value}))


def test_conservative_street_detection():
    assert street_flags(listing(street="ul. Jana Pawła II 12")) == []
    flags = street_flags(listing(street="ul. Krakowska Mieszkanie dwupoziomowe"))
    assert ("HIGH_CONFIDENCE", "marketing_or_interior_prose") in flags
    assert ("HIGH_CONFIDENCE", "html_artifact") in street_flags(listing(street="<b>Test</b>"))
    assert ("HIGH_CONFIDENCE", "house_title_fragment") in street_flags(
        listing(street="ul. Polna Dom szeregowy", title="Dom szeregowy, ul. Polna")
    )


def test_condition_validation_and_developer_finish():
    assert "invalid_condition" in categories(listing(condition="excellent"))
    row = listing(condition="new", title="Nowy dom stan deweloperski")
    findings = inspect_rows([row], as_of_year=2026)
    disagreement = next(f for f in findings if f["category"] == "condition_local_text_disagreement")
    assert disagreement["evidence"]["local_text_class"] == "developer_standard"
    assert disagreement["priority"] == "P1"


def test_title_income_price_and_partial_ownership_are_reviewed():
    assert "price_matches_title_income" in categories(
        listing(
            title="Investment unit | 7 150 zł miesięcznego przychodu",
            price_pln=7150,
        )
    )
    assert "price_matches_title_income" not in categories(
        listing(
            title="Investment unit | 7 150 zł miesięcznego przychodu",
            price_pln=884000,
        )
    )
    assert "ownership_scope_review" in categories(listing(title="Sprzedaż udziałów w domu"))
    assert "floor_exceeds_total_floors" in categories(listing(floor=3, total_floors=2))


@pytest.mark.parametrize(
    "year,expected",
    [
        (0, "invalid_year"),
        (2040, "invalid_year"),
        (2030, "suspicious_year"),
        (2027, "year_review"),
        (1600, "suspicious_year"),
    ],
)
def test_year_validation(year, expected):
    assert expected in categories(listing(construction_year=year))


def test_identity_conflicts_and_expected_namespaces():
    assert "identity_url_token_disagreement" not in categories(listing())
    assert "identity_url_token_disagreement" in categories(listing(source_listing_id="IDother"))
    assert "url_malformed_or_host_mismatch" in categories(
        listing(url="https://otodom.pl.evil.test/pl/oferta/synthetic-IDabc123")
    )
    olx = listing(
        source="olx",
        source_listing_id="123456789",
        url="https://www.olx.pl/d/oferta/example-CID3-IDabc.html",
    )
    assert "identity_url_token_disagreement" not in categories(olx)
    assert "olx_identity_namespace_unverified" in categories(olx)
    # A title slug containing 'dom' is not an authoritative typed route.
    assert "identity_url_property_type_conflict" not in categories(
        listing(url="https://www.otodom.pl/pl/oferta/dom-w-cenie-mieszkania-IDabc123")
    )
    duplicate = inspect_rows([listing(), listing(id=2)], as_of_year=2026)
    assert len([f for f in duplicate if f["category"] == "duplicate_same_source_identity"]) == 2


def test_audit_is_read_only_deterministic_and_groups_origins(database, tmp_path, monkeypatch):
    digest = hashlib.sha256(database.read_bytes()).hexdigest()
    original_connect = sqlite3.connect
    modes = []

    def observed_connect(database_uri, **kwargs):
        modes.append((database_uri, kwargs))
        db = original_connect(database_uri, **kwargs)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            db.execute("UPDATE listings SET price_pln=1")
        return db

    monkeypatch.setattr(sqlite3, "connect", observed_connect)
    first = audit_database(database, as_of_year=2026)
    assert first == audit_database(database, as_of_year=2026)
    assert first["origin_counts"] == {"MONITORED": 1, "SEEDED": 1}
    assert first["grouped"]["inventory_origin"]["SEEDED"]["count"] == 1
    assert (
        main(
            [
                "--database",
                str(database),
                "--output-dir",
                str(tmp_path / "audit"),
                "--as-of-year",
                "2026",
            ]
        )
        == 0
    )
    saved = json.loads((tmp_path / "audit/inventory-quality-summary.json").read_text())
    assert saved["completeness"]["has_parking"]["false"] == 1
    assert all("?mode=ro" in uri and options["uri"] for uri, options in modes)
    assert hashlib.sha256(database.read_bytes()).hexdigest() == digest


def test_missing_database_does_not_create_file(tmp_path):
    path = tmp_path / "missing.db"
    with pytest.raises(SystemExit):
        main(["--database", str(path), "--output-dir", str(tmp_path), "--as-of-year", "2026"])
    assert not path.exists()


def test_output_cannot_replace_database(tmp_path):
    path = tmp_path / "inventory-quality-summary.json"
    path.write_bytes(b"this input must survive")
    with pytest.raises(SystemExit):
        main(["--database", str(path), "--output-dir", str(tmp_path), "--as-of-year", "2026"])
    assert path.read_bytes() == b"this input must survive"


def test_output_hard_link_cannot_replace_database(database, tmp_path):
    output = tmp_path / "inventory-quality-summary.json"
    try:
        output.hardlink_to(database)
    except OSError:
        pytest.skip("Filesystem does not support hard links")
    original = database.read_bytes()
    with pytest.raises(SystemExit):
        main(["--database", str(database), "--output-dir", str(tmp_path), "--as-of-year", "2026"])
    assert database.read_bytes() == original
