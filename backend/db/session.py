from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlparse

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from core.config import load_settings, normalize_database_url
from db.base import Base


def build_engine(database_url: str | None = None) -> Engine:
    """Create SQLAlchemy engine configured for SQLite, standard Postgres, or Neon pooled Postgres."""
    url = normalize_database_url(database_url) if database_url else load_settings().database_url
    connect_args: dict = {}
    engine_kwargs: dict = {"pool_pre_ping": True}

    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
    else:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        is_neon = host.endswith(".neon.tech")
        is_pooled = "-pooler" in host

        engine_kwargs["pool_size"] = 5
        engine_kwargs["max_overflow"] = 5
        # Neon Free computes scale to zero after 5 minutes; recycle cleanly before suspend
        engine_kwargs["pool_recycle"] = 240 if is_neon else 1800

        if is_neon:
            connect_args["connect_timeout"] = 15
            if "sslmode=" not in parsed.query:
                connect_args["sslmode"] = "require"
        if is_pooled and url.startswith("postgresql+psycopg"):
            # Prevent prepared statement collisions across PgBouncer transaction-mode pooler backends
            connect_args["prepare_threshold"] = None

    engine = create_engine(url, connect_args=connect_args, **engine_kwargs)

    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _enable_sqlite_fk(dbapi_conn, _conn_record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def init_db_schema(engine: Engine) -> None:
    """Create tables if needed (intended for tests/SQLite dev; production uses Alembic)."""
    import db.models  # noqa: F401

    Base.metadata.create_all(bind=engine)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Provide transactional SQLAlchemy session scope with automatic rollback on errors."""
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
