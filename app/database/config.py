"""Database engine and explicit schema initialization."""

from pathlib import Path

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url

from app.database.models import Base

DEFAULT_DATABASE_URL = "sqlite:///data/property_radar.db"


def create_database_engine(database_url: str = DEFAULT_DATABASE_URL) -> Engine:
    """Create an unconnected SQLAlchemy engine for the configured database URL."""

    return create_engine(database_url)


def initialize_database(engine: Engine) -> None:
    """Create runtime directories when needed and initialize database tables."""

    url = make_url(str(engine.url))
    if url.drivername.startswith("sqlite") and url.database not in {None, ":memory:"}:
        Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    Base.metadata.create_all(engine)

