"""Database engine and explicit schema initialization."""

from pathlib import Path

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.engine import make_url

from app.database.models import Base
from app.normalize.buyer_criteria import CRITERIA_COLUMNS

DEFAULT_DATABASE_URL = "sqlite:///data/property_radar.db"


def create_database_engine(database_url: str = DEFAULT_DATABASE_URL) -> Engine:
    """Create an unconnected SQLAlchemy engine for the configured database URL."""

    engine = create_engine(database_url)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")

    return engine


def initialize_database(engine: Engine) -> None:
    """Create runtime directories when needed and initialize database tables."""

    url = make_url(str(engine.url))
    if url.drivername.startswith("sqlite") and url.database not in {None, ":memory:"}:
        Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(engine)
    _add_missing_listing_columns(engine)


def _add_missing_listing_columns(engine: Engine) -> None:
    """Apply the additive SQLite migration used by existing local databases."""

    if engine.dialect.name != "sqlite" or "listings" not in inspect(engine).get_table_names():
        return
    existing = {column["name"] for column in inspect(engine).get_columns("listings")}
    additions = {
        **CRITERIA_COLUMNS,
        "opportunity_score": "INTEGER",
        "opportunity_tier": "VARCHAR(30)",
        "is_shortlisted": "BOOLEAN",
        "scoring_reasons": "TEXT",
        "scoring_cautions": "TEXT",
        "opportunity_scored_at": "DATETIME",
        "translated_title_tr": "TEXT",
        "translation_source_title": "TEXT",
        "translation_normalization_version": "INTEGER",
        "inventory_origin": "VARCHAR(20) NOT NULL DEFAULT 'MONITORED'",
    }
    with engine.begin() as connection:
        for name, sql_type in additions.items():
            if name not in existing:
                connection.execute(text(f"ALTER TABLE listings ADD COLUMN {name} {sql_type}"))

    manual_existing = {
        column["name"] for column in inspect(engine).get_columns("manual_listing_enrichments")
    }
    with engine.begin() as connection:
        for name, sql_type in {**CRITERIA_COLUMNS, "total_floors": "INTEGER"}.items():
            if name not in manual_existing:
                connection.execute(text(
                    f"ALTER TABLE manual_listing_enrichments ADD COLUMN {name} {sql_type}"
                ))
