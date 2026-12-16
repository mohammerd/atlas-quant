"""SQLAlchemy engine construction and dependency health checks."""
from __future__ import annotations

from collections.abc import Generator

from fastapi import HTTPException, Request
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker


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


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create request-scoped SQLAlchemy sessions; callers own transactions."""
    return sessionmaker(
        bind=engine,
        class_=Session,
        autoflush=False,
        expire_on_commit=False,
    )


def get_session(request: Request) -> Generator[Session, None, None]:
    """FastAPI dependency for request-scoped sessions without implicit commits."""
    factory: sessionmaker[Session] | None = getattr(request.app.state, "session_factory", None)
    if factory is None:
        raise HTTPException(
            status_code=503,
            detail={
                "status": "not_ready",
                "dependency": "database",
                "reason": "not_configured",
            },
        )
    session = factory()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
