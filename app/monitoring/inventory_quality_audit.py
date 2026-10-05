"""Offline inventory audit; explicit SQLite input, no writes to it or network access."""

import argparse
import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit, urlunsplit

from app.location_classification import classify_buyer_location, normalize_locality
from app.normalize import classify_property_condition, extract_alert_facts
from app.telegram.presentation import resolve_listing_url

CONDITIONS = {
    "new",
    "modern",
    "fully_renovated",
    "needs_renovation",
    "developer_standard",
    "unknown",
}
HOSTS = {
    "otodom": "otodom.pl",
    "olx": "olx.pl",
    "morizon": "morizon.pl",
    "gratka": "gratka.pl",
    "nieruchomosci_online": "nieruchomosci-online.pl",
    "domiporta": "domiporta.pl",
}
IDENTITIES = {
    "otodom": r"(?:fallback-[a-f0-9]{24}|url-[a-f0-9]{24}|ID[A-Za-z0-9]+)",
    "olx": r"(?:[1-9][0-9]*|url-[a-f0-9]{24})",
    "morizon": r"mzn[0-9]+",
    "gratka": r"[1-9][0-9]*",
    "nieruchomosci_online": r"[1-9][0-9]*",
    "domiporta": r"(?:dprp-)?[1-9][0-9]*",
}
BOOLEAN_FIELDS = {"has_parking", "has_garden", "has_balcony", "has_terrace", "is_shortlisted"}
NON_FACT_FIELDS = {
    "id",
    "translated_title_tr",
    "translation_source_title",
    "translation_normalization_version",
}
STREET_MARKETING = re.compile(
    r"\b(?:mieszkan\w*|apartament\w*|pokoj\w*|pokoje|pokoi|sprzeda\w*|"
    r"powierzchn\w*|balkon\w*|gotow\w*|wyremont\w*|przestronn\w*|"
    r"inwestycj\w*|ofert\w*|sypialni\w*|kuchni\w*|stan\s+deweloperski)\b",
    re.I,
)
STREET_UNITS = re.compile(r"\d\s*(?:m2|m²|zł|pln)\b|\d\s*[- ]?pokoj", re.I)
YEAR_TEXT = re.compile(r"(?:rok\s+budowy\s*[:\-]?|wybudowan\w*\s+w)\s*(\d{4})", re.I)


def missing(value):
    return value is None or isinstance(value, str) and not value.strip()


def coverage(rows, fields):
    result = {}
    for field in fields:
        values = [row.get(field) for row in rows]
        absent = sum(missing(v) for v in values)
        unknown = sum(isinstance(v, str) and v.casefold() == "unknown" for v in values)
        invalid_bool = sum(not missing(v) and v not in (0, 1) for v in values)
        known = len(rows) - absent - unknown
        if field in BOOLEAN_FIELDS:
            known = len(rows) - absent - invalid_bool
        result[field] = {
            "missing": absent,
            "unknown_explicit": unknown,
            "known": known,
            "coverage_percent": round(100 * known / len(rows), 2) if rows else 0,
        }
        if field in BOOLEAN_FIELDS:
            result[field].update(
                true=sum(v == 1 for v in values),
                false=sum(v == 0 for v in values),
                invalid=invalid_bool,
                unknown_total=absent + unknown,
            )
    return result


def counts(rows, field):
    return dict(
        sorted(
            Counter(
                "MISSING" if missing(row.get(field)) else str(row[field]) for row in rows
            ).items()
        )
    )


def score_summary(rows):
    values = [
        r.get("opportunity_score")
        for r in rows
        if isinstance(r.get("opportunity_score"), (int, float))
    ]
    return {
        "scored": len(values),
        "min": min(values) if values else None,
        "max": max(values) if values else None,
        "median": median(values) if values else None,
        "mean": round(sum(values) / len(values), 2) if values else None,
        "tiers": counts(rows, "opportunity_tier"),
    }


def street_flags(row):
    street = str(row.get("street") or "").strip()
    if not street:
        return []
    high, possible = [], []
    if re.search(r"<[^>]+>|&(?:nbsp|lt|gt);", street):
        high.append("html_artifact")
    if street.casefold() == str(row.get("title") or "").strip().casefold():
        high.append("duplicates_title")
    if STREET_MARKETING.search(street):
        high.append("marketing_or_interior_prose")
    if re.search(r"\bdom\b", street, re.I) and re.search(
        r"\bdom\b", str(row.get("title") or ""), re.I
    ):
        high.append("house_title_fragment")
    if len(re.findall(r"\bos\.", street, re.I)) > 1:
        possible.append("repeated_estate_label")
    if re.search(r"\bos\.", street, re.I) and not re.match(r"^ul\.\s+os\.", street, re.I):
        possible.append("estate_name_appended_to_street")
    if STREET_UNITS.search(street):
        high.append("area_price_or_rooms_fragment")
    if len(street) > 80:
        possible.append("over_80_characters")
    if len(street.split()) > 9:
        possible.append("over_9_words")
    if row.get("district") and normalize_locality(street) == normalize_locality(row["district"]):
        possible.append("same_as_district")
    return [("HIGH_CONFIDENCE", reason) for reason in high] + [
        ("POSSIBLE", reason) for reason in possible
    ]


def url_facts(row):
    """Validate locally; preserve ID token case and do not equate cross-source URLs."""
    raw = row.get("url") or ""
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").casefold()
        valid = (
            parts.scheme in {"http", "https"}
            and bool(host)
            and parts.username is None
            and parts.password is None
            and parts.port in (None, 80, 443)
            and not re.search(r"[\s\\]", raw)
        )
    except ValueError:
        return {"valid": False, "host_mismatch": False, "canonical": None, "token": None}
    expected = HOSTS.get(row.get("source"))
    mismatch = bool(expected and not (host == expected or host.endswith("." + expected)))
    canonical, token, url_type = None, None, None
    if valid and not mismatch:
        if row.get("source") == "otodom":
            canonical = resolve_listing_url(raw).canonical_url
        else:
            canonical = urlunsplit(("https", host.removeprefix("www."), parts.path, "", ""))
        path = urlsplit(canonical).path if canonical else ""
        source = row.get("source")
        patterns = {
            "otodom": r"-(ID[A-Za-z0-9]+)(?:\.html)?$",
            "olx": r"-ID([A-Za-z0-9]+)\.html$",
            "morizon": r"\b(mzn\d+)\b",
            "gratka": r"/ob/([1-9][0-9]*)$",
            "nieruchomosci_online": r"/([1-9][0-9]*)\.html$",
            "domiporta": r"/([1-9][0-9]*)$",
        }
        match = re.search(patterns.get(source, r"(?!)"), path, re.I)
        token = match[1] if match else None
        if source == "domiporta" and "/nowe/ogloszenie/" in path:
            match = re.search(r"_([1-9][0-9]*)$", path)
            token = "dprp-" + match[1] if match else None
        if source == "morizon" and token:
            token = token.casefold()
        # Otodom/OLX slugs are titles, not authoritative property-type routes.
        if source not in {"otodom", "olx"} and re.search(
            r"sprzedam-dom-|sprzedaz-dom-|/dom(?:-|,|/)", path
        ):
            url_type = "house"
        elif source not in {"otodom", "olx"} and re.search(
            r"sprzedam-(?:mieszkanie|kawalerke)-|sprzedaz-mieszkanie-|"
            r"/(?:nowe-)?mieszkanie(?:-|,|/)",
            path,
        ):
            url_type = "apartment"
    return dict(
        valid=bool(valid),
        host_mismatch=mismatch,
        canonical=canonical,
        token=token,
        url_type=url_type,
    )


def inspect_rows(rows, *, as_of_year):
    findings = []

    def add(row, category, priority, confidence, evidence, method):
        findings.append(
            dict(
                listing_id=row["id"],
                source=row.get("source"),
                origin=row.get("inventory_origin"),
                category=category,
                priority=priority,
                confidence=confidence,
                evidence=evidence,
                remediation=method,
            )
        )

    identities, urls = defaultdict(list), defaultdict(list)
    for row in rows:
        source, identity = row.get("source"), row.get("source_listing_id")
        identities[(source, identity)].append(row)
        for field, vocabulary in (
            ("property_type", {"apartment", "house"}),
            ("transaction_type", {"sale", "rent"}),
            ("inventory_origin", {"MONITORED", "SEEDED"}),
            ("market_type", {"primary", "secondary", "unknown"}),
        ):
            if row.get(field) not in vocabulary:
                add(
                    row,
                    "invalid_" + field,
                    "P0",
                    "DEFINITELY_INVALID",
                    {field: row.get(field)},
                    "E",
                )
        condition = row.get("condition")
        floor, total_floors = row.get("floor"), row.get("total_floors")
        if isinstance(floor, int) and isinstance(total_floors, int) and floor > total_floors:
            add(
                row,
                "floor_exceeds_total_floors",
                "P1",
                "REVIEW",
                {"floor": floor, "total_floors": total_floors},
                "B",
            )
        if not missing(condition) and condition not in CONDITIONS:
            add(row, "invalid_condition", "P1", "DEFINITELY_INVALID", {"condition": condition}, "E")
        for field in BOOLEAN_FIELDS & row.keys():
            if row[field] is not None and row[field] not in (0, 1):
                add(row, "invalid_" + field, "P0", "DEFINITELY_INVALID", {field: row[field]}, "E")
        for field in ("price_pln", "area_m2", "rooms"):
            value = row.get(field)
            if missing(value):
                add(row, "missing_" + field, "P2", "HIGH_CONFIDENCE", {}, "D")
            elif (
                not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
                or field in {"rooms", "price_pln"}
                and int(value) != value
            ):
                add(row, "invalid_" + field, "P1", "DEFINITELY_INVALID", {field: value}, "E")
        price, area, rooms = (row.get(f) for f in ("price_pln", "area_m2", "rooms"))
        income = re.search(
            r"(\d[\d\s]*\d|\d)\s*zł\s*miesięcznego\s+(?:przychodu|dochodu)",
            str(row.get("title") or ""),
            re.I,
        )
        if income and int(re.sub(r"\s", "", income[1])) == price:
            add(
                row,
                "price_matches_title_income",
                "P1",
                "HIGH_CONFIDENCE",
                {"price": price, "title_income_match": income[0]},
                "B",
            )
        if isinstance(price, (int, float)) and isinstance(area, (int, float)) and area > 0:
            ratio = price / area
            suspicious = (
                price < 50000
                or price > 20000000
                or area < 10
                or area > 2000
                or ratio < 1000
                or ratio > 60000
            )
            review = (
                price < 150000
                or price > 10000000
                or area < 20
                or area > 500
                or ratio < 3000
                or ratio > 40000
            )
            if suspicious or review:
                add(
                    row,
                    "dimensions_outlier",
                    "P1",
                    "HIGHLY_SUSPICIOUS" if suspicious else "REVIEW",
                    dict(price=price, area=area, price_per_m2=round(ratio, 2)),
                    "E",
                )
            if row.get("property_type") == "apartment" and area > 250:
                add(row, "apartment_area_over_250", "P1", "REVIEW", {"area": area}, "E")
            if row.get("property_type") == "house" and area < 40:
                add(row, "house_area_under_40", "P1", "REVIEW", {"area": area}, "E")
            if isinstance(rooms, (int, float)) and rooms > 0:
                if rooms > 20 or area / rooms < 8 or area / rooms > 100:
                    add(row, "room_area_review", "P1", "REVIEW", dict(rooms=rooms, area=area), "E")
        for confidence, reason in street_flags(row):
            add(
                row,
                "street_contamination_" + confidence.lower(),
                "P1",
                confidence,
                dict(reason=reason, street=row.get("street"), title=row.get("title")),
                "B",
            )
        city = row.get("city") or ""
        if missing(city):
            add(row, "missing_city", "P1", "HIGH_CONFIDENCE", {}, "B")
        elif re.match(r"^(?:osiedle|os\.|ul\.|ulica)\s", city, re.I):
            add(row, "non_locality_city", "P1", "HIGH_CONFIDENCE", {"city": city}, "B")
        elif normalize_locality(city) == "krakow" and city != "Kraków":
            add(row, "city_spelling_alias", "P3", "HIGH_CONFIDENCE", {"city": city}, "A")
        text = " ".join(str(row.get(f) or "") for f in ("title", "description"))
        if match := re.search(r"\budział(?:ów|u|y)?\b|\bTBS\b", text, re.I):
            add(
                row,
                "ownership_scope_review",
                "P1",
                "REVIEW",
                {"text_match": match[0], "title": row.get("title")},
                "E",
            )
        detected_condition = classify_property_condition(text).value
        if detected_condition != "unknown" and detected_condition != condition:
            add(
                row,
                "condition_local_text_disagreement",
                "P2" if missing(condition) or condition == "unknown" else "P1",
                "REVIEW",
                dict(stored=condition, local_text_class=detected_condition, title=row.get("title")),
                "B",
            )
        if condition == "new":
            add(
                row,
                "legacy_new_finish_unverified",
                "P1",
                "REVIEW",
                {"title": row.get("title")},
                "E",
            )
        facts = extract_alert_facts(text)
        parking = row.get("has_parking")
        if facts.parking is not None and (parking is None or bool(parking) != facts.parking):
            add(
                row,
                "parking_local_text_disagreement",
                "P2" if parking is None else "P1",
                "REVIEW",
                dict(stored=parking, text_value=facts.parking, text_match=facts.parking_evidence),
                "B",
            )
        if parking == 0 and facts.parking is None and not row.get("parking_description"):
            add(row, "parking_false_without_local_evidence", "P0", "REVIEW", {}, "E")
        year = row.get("construction_year")
        if year is not None:
            if not isinstance(year, int) or year <= 0 or year > as_of_year + 10:
                add(row, "invalid_year", "P1", "DEFINITELY_INVALID", {"year": year}, "E")
            elif year > as_of_year + 3 or year < 1700:
                add(row, "suspicious_year", "P1", "HIGHLY_SUSPICIOUS", {"year": year}, "E")
            elif year > as_of_year or year < 1850:
                add(row, "year_review", "P1", "REVIEW", {"year": year}, "E")
        elif match := YEAR_TEXT.search(text):
            add(row, "year_in_local_text", "P2", "REVIEW", {"text_match": match[0]}, "B")
        if (
            missing(identity)
            or source not in IDENTITIES
            or not re.fullmatch(IDENTITIES.get(source, r"(?!)"), str(identity))
        ):
            add(row, "malformed_identity", "P0", "HIGH_CONFIDENCE", {"identity": identity}, "E")
        elif str(identity).startswith("fallback-"):
            add(row, "fallback_identity", "P2", "HIGH_CONFIDENCE", {}, "C")
        facts_url = url_facts(row)
        if not facts_url["valid"] or facts_url["host_mismatch"]:
            add(row, "url_malformed_or_host_mismatch", "P0", "HIGH_CONFIDENCE", {}, "E")
        elif facts_url["canonical"] is None or facts_url["token"] is None:
            add(row, "url_without_proven_offer_identity", "P2", "HIGH_CONFIDENCE", {}, "C")
        # OLX card IDs are decimal while URL IDs use a distinct compact namespace.
        # No equivalence/encoding is asserted without evidence from the local card.
        if source == "olx" and facts_url["token"]:
            add(row, "olx_identity_namespace_unverified", "P2", "REVIEW", {}, "B")
        elif facts_url["token"] and facts_url["token"] != identity:
            is_fallback = str(identity).startswith("fallback-")
            add(
                row,
                "identity_url_token_disagreement",
                "P2" if is_fallback else "P0",
                "REVIEW",
                dict(identity=identity, url_token=facts_url["token"]),
                "A",
            )
        if facts_url.get("url_type") and facts_url["url_type"] != row.get("property_type"):
            add(
                row,
                "identity_url_property_type_conflict",
                "P0",
                "HIGH_CONFIDENCE",
                dict(stored=row.get("property_type"), url_type=facts_url["url_type"]),
                "E",
            )
        if facts_url["canonical"]:
            urls[(source, facts_url["canonical"])].append(row)
        score = row.get("opportunity_score")
        if score is not None:
            if not isinstance(score, int) or not 0 <= score <= 100:
                add(row, "invalid_score", "P1", "DEFINITELY_INVALID", {"score": score}, "A")
            else:
                tier = (
                    "HIGHLY_RECOMMENDED"
                    if score >= 80
                    else "WORTH_REVIEWING"
                    if score >= 65
                    else "NORMAL"
                )
                if row.get("opportunity_tier") != tier or row.get("is_shortlisted") != (
                    score >= 65
                ):
                    add(row, "score_metadata_inconsistent", "P1", "HIGH_CONFIDENCE", {}, "A")
    for category, groups in (
        ("duplicate_same_source_identity", identities),
        ("duplicate_same_source_canonical_url", urls),
    ):
        for group in groups.values():
            if len(group) > 1:
                for row in group:
                    add(
                        row,
                        category,
                        "P0",
                        "HIGH_CONFIDENCE",
                        {"related_ids": [r["id"] for r in group]},
                        "E",
                    )
    return findings


def structural_audit(db, tables):
    """Only persisted relationships; no candidate scans or cluster recomputation."""
    issues = []

    def check(name, query):
        evidence = [dict(r) for r in db.execute(query)]
        if evidence:
            issues.append(dict(category=name, count=len(evidence), evidence=evidence))

    if {"property_clusters", "property_cluster_members"} <= tables:
        check(
            "empty_clusters",
            "SELECT c.id FROM property_clusters c LEFT JOIN "
            "property_cluster_members m ON c.id=m.cluster_id WHERE m.id IS NULL",
        )
        check(
            "multiple_memberships",
            "SELECT listing_id, COUNT(*) AS n FROM "
            "property_cluster_members GROUP BY listing_id HAVING COUNT(*)>1",
        )
        check(
            "invalid_membership",
            "SELECT id FROM property_cluster_members WHERE "
            "match_type NOT IN ('EXACT','PROBABLE') OR match_score NOT BETWEEN 0 AND 100",
        )
        check(
            "mixed_property_types",
            "SELECT m.cluster_id, COUNT(DISTINCT l.property_type) AS n "
            "FROM property_cluster_members m JOIN listings l ON l.id=m.listing_id "
            "GROUP BY m.cluster_id HAVING n>1",
        )
        check(
            "listings_without_membership",
            "SELECT l.id FROM listings l LEFT JOIN "
            "property_cluster_members m ON l.id=m.listing_id WHERE m.id IS NULL",
        )
    if "listing_identity_aliases" in tables:
        check(
            "alias_source_conflict",
            "SELECT a.id FROM listing_identity_aliases a JOIN "
            "listings l ON a.listing_id=l.id WHERE a.source!=l.source",
        )
        check(
            "alias_canonical_identity_collision",
            "SELECT a.id FROM listing_identity_aliases a "
            "JOIN listings l ON a.source=l.source AND a.alias_listing_id=l.source_listing_id "
            "WHERE a.listing_id!=l.id",
        )
    seeded_side_effects = {}
    for table in ("price_history", "notification_outbox", "recommendations"):
        if table in tables:
            seeded_side_effects[table] = [
                dict(r)
                for r in db.execute(
                    f'SELECT t.id, t.listing_id FROM "{table}" t JOIN listings l '
                    "ON l.id=t.listing_id WHERE l.inventory_origin='SEEDED'"
                )
            ]
    if "price_history" in tables:
        check(
            "invalid_price_history",
            "SELECT id FROM price_history WHERE previous_price_pln<=0 "
            "OR new_price_pln<=0 OR previous_price_pln=new_price_pln",
        )
    if "notification_outbox" in tables:
        check(
            "invalid_outbox_state",
            "SELECT id FROM notification_outbox WHERE attempts<0 "
            "OR status NOT IN ('PENDING','DELIVERED','FAILED') OR "
            "(status='DELIVERED' AND delivered_at IS NULL) OR "
            "event_type NOT IN ('NEW','PRICE_DROP','PRICE_INCREASE','UNCHANGED')",
        )
    if "buyer_property_followups" in tables:
        check(
            "invalid_followup_state",
            "SELECT id FROM buyer_property_followups WHERE status "
            "NOT IN ('NEW','NEEDS_INFO','CONTACTED','VIEWING_BOOKED','VIEWED',"
            "'FAVORITE','REJECTED')",
        )
    if "buyer_decisions" in tables:
        check(
            "invalid_buyer_decision",
            "SELECT id FROM buyer_decisions WHERE telegram_user_id<=0 "
            "OR decision NOT IN ('INTERESTED','REJECTED','NEEDS_INFO')",
        )
    return dict(
        issues=issues,
        seeded_side_effects=seeded_side_effects,
        pair_symmetry="N/A: cluster membership schema stores no directed pairs",
    )


def audit_database(path, *, as_of_year):
    path = Path(path).resolve(strict=True)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        rows = [dict(r) for r in db.execute("SELECT * FROM listings ORDER BY id")]
        fields = [
            r[1] for r in db.execute("PRAGMA table_info(listings)") if r[1] not in NON_FACT_FIELDS
        ]
        grouped = {}
        for field in ("source", "inventory_origin", "property_type"):
            grouped[field] = {}
            for value in counts(rows, field):
                group = [r for r in rows if str(r.get(field) or "MISSING") == value]
                grouped[field][value] = dict(
                    count=len(group),
                    completeness=coverage(group, fields),
                    origins=counts(group, "inventory_origin"),
                    types=counts(group, "property_type"),
                    conditions=counts(group, "condition"),
                    years=counts(group, "construction_year"),
                    scores=score_summary(group),
                )
        findings = inspect_rows(rows, as_of_year=as_of_year)
        issue_summary = {}
        for category in sorted({f["category"] for f in findings}):
            subset = [f for f in findings if f["category"] == category]
            ids = {f["listing_id"] for f in subset}
            issue_summary[category] = dict(
                affected=len(ids),
                percent=round(100 * len(ids) / len(rows), 2) if rows else 0,
                sources=dict(
                    Counter(f["source"] for f in {f["listing_id"]: f for f in subset}.values())
                ),
                priorities=sorted({f["priority"] for f in subset}),
                confidences=sorted({f["confidence"] for f in subset}),
                remediation=sorted({f["remediation"] for f in subset}),
            )
        scoring_inputs = [
            "price_pln",
            "area_m2",
            "city",
            "district",
            "neighbourhood",
            "has_parking",
            "construction_year",
            "condition",
            "has_garden",
            "has_balcony",
            "has_terrace",
        ]
        core_unknown = lambda r: sum(  # noqa: E731
            missing(r.get(f)) or r.get(f) == "unknown"
            for f in ("has_parking", "construction_year", "condition")
        )
        scoring = {
            "inputs": coverage(rows, scoring_inputs),
            "core_unknown_count_distribution": dict(
                sorted(Counter(core_unknown(r) for r in rows).items())
            ),
            "scored_with_at_least_two_core_unknowns": sum(
                r.get("opportunity_score") is not None and core_unknown(r) >= 2 for r in rows
            ),
            "scored_with_all_three_core_unknowns": sum(
                r.get("opportunity_score") is not None and core_unknown(r) == 3 for r in rows
            ),
            "by_source": {
                s: dict(
                    count=len(g := [r for r in rows if r["source"] == s]),
                    two_or_more_unknown=sum(core_unknown(r) >= 2 for r in g),
                    inputs=coverage(g, scoring_inputs),
                )
                for s in counts(rows, "source")
            },
        }
        distributions = {}
        for table, columns in {
            "notification_outbox": ("status", "event_type"),
            "buyer_property_followups": ("status",),
            "manual_listing_enrichments": ("parking_status", "condition"),
        }.items():
            if table in tables:
                distributions[table] = {
                    column: dict(
                        ("MISSING" if r[0] is None else str(r[0]), r[1])
                        for r in db.execute(
                            f'SELECT "{column}", COUNT(*) FROM "{table}" GROUP BY "{column}"'
                        )
                    )
                    for column in columns
                }
        return dict(
            schema_version=1,
            database=str(path),
            as_of_year=as_of_year,
            inventory_count=len(rows),
            integrity_check=[r[0] for r in db.execute("PRAGMA integrity_check")],
            foreign_key_check=[list(r) for r in db.execute("PRAGMA foreign_key_check")],
            table_counts={
                t: db.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in sorted(tables)
            },
            source_counts=counts(rows, "source"),
            type_counts=counts(rows, "property_type"),
            origin_counts=counts(rows, "inventory_origin"),
            completeness=coverage(rows, fields),
            grouped=grouped,
            scoring=scoring,
            score_summary=score_summary(rows),
            condition_distribution=counts(rows, "condition"),
            year_2015_plus=sum(
                isinstance(r.get("construction_year"), int) and r["construction_year"] >= 2015
                for r in rows
            ),
            location_classes=dict(
                Counter(
                    classify_buyer_location(r.get("city") or "", "Kraków").category.value
                    for r in rows
                )
            ),
            structural=structural_audit(db, tables),
            side_effect_distributions=distributions,
            issue_summary=issue_summary,
            findings=findings,
            historical_condition_records=[
                {
                    f: r.get(f)
                    for f in (
                        "id",
                        "source",
                        "condition",
                        "title",
                        "construction_year",
                        "inventory_origin",
                    )
                }
                for r in rows
                if r["id"] in {1205, 1294}
            ],
        )


def markdown_summary(result):
    lines = [
        "# Read-only inventory quality audit",
        "",
        f"Inventory: **{result['inventory_count']}**; as-of year: {result['as_of_year']}.",
        f"Integrity: {result['integrity_check']}; FK violations: "
        f"{len(result['foreign_key_check'])}.",
        "",
        "Coverage means nonmissing and not explicit UNKNOWN; false is a known boolean.",
        "Unknown nullable booleans are counted under missing, never false.",
        "",
        "## Baseline",
        "",
        "| Source | Count | MONITORED | SEEDED |",
        "|---|---:|---:|---:|",
    ]
    for source, group in result["grouped"]["source"].items():
        lines.append(
            f"| {source} | {group['count']} | {group['origins'].get('MONITORED', 0)} | "
            f"{group['origins'].get('SEEDED', 0)} |"
        )
    lines += [
        "",
        "## Completeness",
        "",
        "| Field | Missing | UNKNOWN | Coverage % |",
        "|---|---:|---:|---:|",
    ]
    for field, data in result["completeness"].items():
        lines.append(
            f"| {field} | {data['missing']} | {data['unknown_explicit']} | "
            f"{data['coverage_percent']} |"
        )
    lines += [
        "",
        "## Findings (overlap allowed)",
        "",
        "| Category | Affected | % | Priority | Confidence | Method |",
        "|---|---:|---:|---|---|---|",
    ]
    for category, data in result["issue_summary"].items():
        lines.append(
            f"| {category} | {data['affected']} | {data['percent']} | "
            f"{','.join(data['priorities'])} | {','.join(data['confidences'])} | "
            f"{','.join(data['remediation'])} |"
        )
    lines += [
        "",
        "A: deterministic local candidate; B: reparse local evidence; "
        "C: future monitoring/email; D: external/manual enrichment; E: human review.",
        "These are candidates, never automatic correction instructions.",
        "",
        "Thresholds: highly suspicious price <50k or >20m PLN, area <10 or >2000 m², "
        "PLN/m² <1000 or >60000. Review price <150k or >10m, area <20 or >500, "
        "PLN/m² <3000 or >40000; apartments >250m², houses <40m²; rooms >20 or "
        "area/rooms <8 or >100. Unusual values are not automatically wrong.",
        "",
        "Year: nonpositive/noninteger or >as-of+10 invalid; <1700 or >as-of+3 suspicious; "
        "<1850 or >as-of review. Condition/parking text disagreement is REVIEW because "
        "full stored descriptions may contain alternatives or shared card text.",
        "",
        "No current availability status exists; counts cover all stored inventory. "
        "No network enrichment, score recalibration, pair scans or cluster rebuild.",
        "",
    ]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--as-of-year", required=True, type=int)
    args = parser.parse_args(argv)
    if not args.database.is_file():
        parser.error("--database must be an existing SQLite file")
    if not 1900 <= args.as_of_year <= 2200:
        parser.error("--as-of-year must be between 1900 and 2200")
    targets = [
        args.output_dir / name
        for name in ("inventory-quality-summary.json", "inventory-quality-summary.md")
    ]
    if any(
        p.resolve() == args.database.resolve()
        or p.is_symlink()
        or p.exists()
        and p.samefile(args.database)
        for p in targets
    ):
        parser.error("output must not overwrite the input database or a linked file")
    result = audit_database(args.database, as_of_year=args.as_of_year)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    targets[0].write_text(
        json.dumps(result, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8"
    )
    targets[1].write_text(markdown_summary(result), encoding="utf-8")
    print(f"Audited {result['inventory_count']} listings read-only; outputs: {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
