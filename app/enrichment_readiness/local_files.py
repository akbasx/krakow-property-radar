"""Explicit local evidence manifests; source adapters supply identity and bounded text."""

import hashlib
import importlib
import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from bs4 import BeautifulSoup

PARSERS = {
    "otodom": ("otodom_html", "OtodomHtmlSnapshotParser"),
    "olx": ("olx_html", "OlxHtmlSnapshotParser"),
    "morizon": ("morizon_html", "MorizonHtmlSnapshotParser"),
    "gratka": ("gratka_html", "GratkaHtmlSnapshotParser"),
    "nieruchomosci_online": ("nieruchomosci_online_html", "NieruchomosciOnlineHtmlSnapshotParser"),
    "domiporta": ("domiporta_html", "DomiportaHtmlSnapshotParser"),
}


def load_manifest(path, rows, as_of_year):
    """No discovery: each local file and its identity binding must be explicitly listed.

    Detail text/HTML is a caller-attested single-listing excerpt, not an arbitrary
    results page. Results pages go through the existing independent adapters.
    Adapter-derived booleans/conditions are deliberately not trusted as evidence:
    older parsers accept generic parking words or resolve first-match conflicts.
    """
    by_id = {r["id"]: r for r in rows}
    by_identity = defaultdict(list)
    for row in rows:
        by_identity[(row["source"], row["source_listing_id"])].append(row["id"])
    result = defaultdict(list)
    diagnostics = []
    if path is None:
        return result, diagnostics
    path = Path(path).resolve(strict=True)
    manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    if (
        not isinstance(manifest, dict)
        or manifest.get("version") != 1
        or not isinstance(manifest.get("files"), list)
    ):
        raise ValueError("Evidence manifest requires version=1 and a files array")
    for index, entry in enumerate(manifest["files"]):
        context = {"entry": index}
        try:
            if not isinstance(entry, dict):
                raise ValueError("Manifest entry must be an object")
            source, kind = entry["source"], entry["kind"]
            if source not in PARSERS:
                raise ValueError("Unsupported evidence source")
            file = Path(entry["path"])
            file = (path.parent / file).resolve(strict=True)
            if not file.is_file():
                raise ValueError("Evidence path must be a local file")
            context["file"] = str(file)
            raw = file.read_bytes()
            reference = {"file": str(file), "sha256": hashlib.sha256(raw).hexdigest()}
            text = raw.decode("utf-8-sig")
            if kind in {"listing_text", "listing_html"}:
                row = by_id.get(entry["listing_id"])
                if row is None or (row["source"], row["source_listing_id"]) != (
                    source,
                    entry["source_listing_id"],
                ):
                    raise ValueError("Evidence binding does not match DB listing identity")
                if kind == "listing_html":
                    soup = BeautifulSoup(text, "html.parser")
                    for node in soup.select("script, style, nav, footer, header, aside, template"):
                        node.decompose()
                    # Inline formatting must not split a label from its value.
                    # Keep block boundaries so a bathroom/roof statement cannot
                    # contaminate another paragraph's unit-condition evidence.
                    for node in soup.select("p, div, li, tr, dl, h1, h2, h3, section, br"):
                        node.append("\n")
                    text = soup.get_text(" ", strip=False)
                result[row["id"]].append((text, kind, reference))
                diagnostics.append({**context, "status": "LOADED", "matched_listings": 1})
            elif kind == "saved_results":
                module, name = PARSERS[source]
                parser = getattr(importlib.import_module(f"app.inventory.{module}"), name)()
                parsed = parser.parse_html(text, observed_at=datetime(as_of_year, 1, 1, tzinfo=UTC))
                if parsed.duplicates:
                    # Existing adapters keep the first duplicate card. Readiness
                    # cannot prove that the discarded copy agrees with it.
                    raise ValueError(
                        "Duplicate result cards require a reviewed single-listing excerpt"
                    )
                matched = unmatched = 0
                for seed in parsed.seeds:
                    listing = seed.listing
                    ids = by_identity[(source, listing.source_listing_id)]
                    if len(ids) != 1:
                        unmatched += 1
                        continue
                    # Descriptions retain source-specific structured labels (for
                    # example NO's Rok budowy attribute) and offer-local snippets.
                    for field in ("title", "description"):
                        value = getattr(listing, field)
                        if value:
                            result[ids[0]].append(
                                (
                                    value,
                                    f"saved_results.{source}.{field}",
                                    {
                                        **reference,
                                        "source_listing_id": listing.source_listing_id,
                                    },
                                )
                            )
                    matched += 1
                diagnostics.append(
                    {
                        **context,
                        "status": "LOADED",
                        "matched_listings": matched,
                        "unmatched_seeds": unmatched,
                        "cards_found": parsed.cards_found,
                        "parser_failures": parsed.failures,
                        "parser_duplicates": parsed.duplicates,
                    }
                )
            else:
                raise ValueError("Unknown evidence kind")
        except (KeyError, TypeError, OSError, UnicodeError, ValueError) as error:
            blocked = []
            if isinstance(entry, dict):
                identity = entry.get("listing_id")
                if isinstance(identity, int) and identity in by_id:
                    blocked = [entry["listing_id"]]
                elif entry.get("kind") == "saved_results":
                    blocked = [r["id"] for r in rows if r["source"] == entry.get("source")]
            diagnostics.append(
                {
                    **context,
                    "status": "INVALID",
                    "error": str(error),
                    "blocked_listing_ids": blocked,
                }
            )
    return result, diagnostics
