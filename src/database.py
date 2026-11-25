"""Database connection and session management (SQLAlchemy + PostgreSQL)."""
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, Session, declarative_base
from sqlalchemy.pool import QueuePool

from src.config import settings


engine = create_engine(
    settings.database.url,
    poolclass=QueuePool,
    pool_size=settings.database.pool_size,
    max_overflow=10,
    pool_pre_ping=True,
    pool_recycle=3600,
    echo=False,
)

Base = declarative_base()


@event.listens_for(engine, "connect")
def set_utf8(dbapi_connection, connection_record):
    with dbapi_connection.cursor() as cursor:
        cursor.execute("SET client_encoding TO 'utf8'")


SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


def init_db() -> None:
    """Create all tables (use Alembic for production migrations)."""
    # Import models here to register them with Base metadata
    from src import models  # noqa: F401
    Base.metadata.create_all(bind=engine)


def drop_db() -> None:
    """Drop all tables (dangerous!)."""
    from src import models  # noqa: F401
    Base.metadata.drop_all(bind=engine)


@contextmanager
def get_db() -> Session:
    """Context manager for database session."""
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_db_session() -> Session:
    """FastAPI-style dependency (for future API)."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()