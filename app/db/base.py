"""SQLAlchemy 2.0 engine, session lifecycle, and dialect-aware base types."""

from contextlib import contextmanager
from typing import Generator, Optional

from sqlalchemy import JSON, Engine, create_engine, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


# Cross-dialect JSON type: native JSONB on PostgreSQL, standard JSON on SQLite
JSONVariant = JSON().with_variant(postgresql.JSONB(astext_type=None), "postgresql")


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


class DatabaseManager:
    """Manages SQLAlchemy engine and session factory lifecycle."""

    def __init__(self, database_url: Optional[str] = None, echo: bool = False) -> None:
        settings = get_settings()
        self.database_url = database_url or settings.database_url
        self.echo = echo or settings.sql_echo
        self.engine = self._create_engine(self.database_url, self.echo)
        self.session_factory = sessionmaker(
            bind=self.engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
            class_=Session,
        )

    @staticmethod
    def _create_engine(database_url: str, echo: bool) -> Engine:
        is_sqlite = database_url.startswith("sqlite")
        if is_sqlite:
            return create_engine(
                database_url,
                echo=echo,
                connect_args={"check_same_thread": False},
                future=True,
            )
        return create_engine(
            database_url,
            echo=echo,
            pool_pre_ping=True,
            pool_size=10,
            max_overflow=20,
            future=True,
        )

    def create_tables(self) -> None:
        """Create schema tables if they do not exist and ensure PostgreSQL FTS index."""
        # Import models so metadata is fully registered before create_all
        import app.db.models  # noqa: F401

        Base.metadata.create_all(bind=self.engine)
        if self.engine.dialect.name == "postgresql":
            with self.engine.begin() as conn:
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS ix_code_chunks_fts "
                        "ON code_chunks USING gin (to_tsvector('english', content))"
                    )
                )

    @contextmanager
    def session_scope(self) -> Generator[Session, None, None]:
        """Provide a transactional SQLAlchemy Session scope."""
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def close(self) -> None:
        """Dispose underlying engine connection pool."""
        self.engine.dispose()


_db_manager: Optional[DatabaseManager] = None


def get_db_manager() -> DatabaseManager:
    """Return the singleton DatabaseManager instance."""
    global _db_manager
    if _db_manager is None:
        _db_manager = DatabaseManager()
    return _db_manager


def reset_db_manager(database_url: Optional[str] = None) -> DatabaseManager:
    """Reset the singleton DatabaseManager (used in tests or reconfiguration)."""
    global _db_manager
    if _db_manager is not None:
        _db_manager.close()
    _db_manager = DatabaseManager(database_url=database_url)
    return _db_manager


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a request-scoped database session."""
    manager = get_db_manager()
    session = manager.session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
