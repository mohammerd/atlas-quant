"""SQLAlchemy engine construction and dependency health checks."""
from __future__ import annotations

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError


def create_database_engine(database_url: str | None) -> Engine | None:
    """Create a pooled engine when a database URL is configured."""
    if database_url is None:
        return None
    if database_url.startswith("sqlite"):
        return create_engine(
            database_url,
            connect_args={"check_same_thread": False},
            pool_pre_ping=True,
        )
    return create_engine(database_url, pool_pre_ping=True)


def check_database_connection(engine: Engine) -> bool:
    """Run a minimal query without exposing credentials or driver details."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return False
    return True
