from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import ROOT, get_settings

_embedded = None  # Håller den inbyggda servern vid liv så länge processen lever.


def database_url() -> str:
    global _embedded
    settings = get_settings()
    if settings.database_url:
        return settings.database_url
    if settings.environment == "production":
        raise RuntimeError("DATABASE_URL måste anges i produktion")
    import pgserver

    path = ROOT / ".devdb"
    _embedded = pgserver.get_server(path)
    return _embedded.get_uri().replace("postgresql://", "postgresql+psycopg://", 1)


@lru_cache
def get_engine() -> Engine:
    return create_engine(database_url(), pool_pre_ping=True)


def new_session() -> Session:
    return sessionmaker(get_engine(), expire_on_commit=False)()


def get_db() -> Iterator[Session]:
    with new_session() as session:
        yield session
