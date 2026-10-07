"""Read-only enrichment readiness from an explicitly supplied local SQLite file.

Reports go to stdout only. No environment, default DB, persistence or delivery.
"""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from app.enrichment_readiness.analysis import analyze, render_markdown
from app.enrichment_readiness.local_files import PARSERS


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--as-of-year", type=int, required=True)
    parser.add_argument("--field", choices=("parking", "year", "condition", "all"), default="all")
    parser.add_argument("--source", choices=sorted(PARSERS))
    parser.add_argument("--listing-id", type=int, action="append")
    parser.add_argument("--evidence-manifest", type=Path)
    parser.add_argument("--format", choices=("json", "markdown"), default="markdown")
    args = parser.parse_args(argv)
    try:
        report = analyze(
            args.database,
            as_of_year=args.as_of_year,
            fields=("parking", "year", "condition") if args.field == "all" else (args.field,),
            source=args.source,
            listing_ids=set(args.listing_id) if args.listing_id is not None else None,
            evidence_manifest=args.evidence_manifest,
        )
        output = (
            json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
            if args.format == "json"
            else render_markdown(report)
        )
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(output)
        return 0
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"Readiness refused: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
