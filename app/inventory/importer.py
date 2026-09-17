"""Load source-neutral JSON or CSV exports into shared listing models."""

import csv
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.inventory.models import InventorySeed
from app.models.property_listing import PropertyListing


class InventoryImportError(ValueError):
    """Raised when an inventory export cannot be safely normalized."""


def load_inventory_file(path: str | Path) -> list[InventorySeed]:
    """Load `.json` or `.csv` rows without source-specific assumptions."""

    input_path = Path(path)
    try:
        if input_path.suffix.casefold() == ".json":
            payload = json.loads(input_path.read_text(encoding="utf-8"))
            rows = payload.get("listings") if isinstance(payload, dict) else payload
        elif input_path.suffix.casefold() == ".csv":
            with input_path.open(encoding="utf-8-sig", newline="") as stream:
                rows = [
                    {key: _decode_csv_value(value) for key, value in row.items()}
                    for row in csv.DictReader(stream)
                ]
        else:
            raise InventoryImportError("Inventory file must use .json or .csv.")
    except (OSError, UnicodeError, csv.Error, json.JSONDecodeError) as error:
        raise InventoryImportError(f"Unable to read inventory file: {input_path}") from error

    if not isinstance(rows, list):
        raise InventoryImportError("Inventory content must be a list of listing objects.")
    seeds: list[InventorySeed] = []
    for position, raw_row in enumerate(rows, start=1):
        try:
            if not isinstance(raw_row, dict):
                raise TypeError("row is not an object")
            row = dict(raw_row)
            observed_value = row.pop("observed_at", None)
            last_seen_value = row.pop("last_seen_at", observed_value)
            first_seen_value = row.pop("first_seen_at", last_seen_value)
            last_seen_at = _parse_timestamp(last_seen_value, "last_seen_at")
            first_seen_at = _parse_timestamp(first_seen_value, "first_seen_at")
            if first_seen_at > last_seen_at:
                raise ValueError("first_seen_at cannot be later than last_seen_at")
            nested = row.pop("listing", None)
            if nested is not None:
                if row or not isinstance(nested, dict):
                    raise ValueError("nested listing rows cannot contain extra fields")
                row = nested
            row.setdefault("fetched_at", last_seen_at)
            listing = PropertyListing.model_validate(row)
            seeds.append(
                InventorySeed(
                    listing=listing,
                    first_seen_at=first_seen_at,
                    last_seen_at=last_seen_at,
                )
            )
        except (TypeError, ValueError, ValidationError) as error:
            raise InventoryImportError(f"Invalid inventory row {position}: {error}") from error
    return seeds


def _parse_timestamp(value: Any, field_name: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(
            f"{field_name} is required and must be an ISO-8601 timestamp"
        )
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"{field_name} must include a UTC offset")
    return parsed.astimezone(UTC)


def _decode_csv_value(value: str | None) -> Any:
    if value is None or not value.strip():
        return None
    stripped = value.strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return stripped
