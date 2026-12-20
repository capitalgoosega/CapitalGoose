from datetime import datetime, timezone

from sqlalchemy import DateTime, create_engine, event
from sqlalchemy.orm import sessionmaker, declarative_base
from app.core.config import settings

_is_sqlite = settings.database_url.startswith("sqlite")
connect_args = {"check_same_thread": False} if _is_sqlite else {}
engine = create_engine(settings.database_url, connect_args=connect_args, pool_pre_ping=not _is_sqlite)
SessionLocal = sessionmaker(bind=engine)
Base = declarative_base()


if _is_sqlite:
    # SQLite has no time zones: it hands back naive datetimes, and comparing those
    # with datetime.now(timezone.utc) raises. Everything we store is UTC, so mark
    # loaded values as UTC. Postgres keeps time zones itself and needs none of this.
    def _mark_utc(target, *_args):
        for column in target.__table__.columns:
            if isinstance(column.type, DateTime):
                key = target.__mapper__.get_property_by_column(column).key
                value = target.__dict__.get(key)
                if isinstance(value, datetime) and value.tzinfo is None:
                    target.__dict__[key] = value.replace(tzinfo=timezone.utc)

    event.listen(Base, "load", _mark_utc, propagate=True)
    event.listen(Base, "refresh", _mark_utc, propagate=True)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
