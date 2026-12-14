import threading
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings

_ENGINE_CACHE: dict[tuple[str, bool], tuple[Engine, sessionmaker[Session]]] = {}
_CACHE_LOCK = threading.Lock()


def _configure_sqlite_pragmas(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()


def get_engine(settings: Settings) -> Engine:
    db_url = settings.resolved_database_url
    key = (db_url, settings.database_echo)
    with _CACHE_LOCK:
        if key not in _ENGINE_CACHE:
            connect_args = {"check_same_thread": False} if db_url.startswith("sqlite") else {}
            engine = create_engine(
                db_url,
                echo=settings.database_echo,
                pool_pre_ping=True,
                connect_args=connect_args,
            )
            if db_url.startswith("sqlite"):
                _configure_sqlite_pragmas(engine)
            factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
            _ENGINE_CACHE[key] = (engine, factory)
        return _ENGINE_CACHE[key][0]


def get_session_factory(settings: Settings) -> sessionmaker[Session]:
    db_url = settings.resolved_database_url
    key = (db_url, settings.database_echo)
    with _CACHE_LOCK:
        if key not in _ENGINE_CACHE:
            get_engine(settings)
        return _ENGINE_CACHE[key][1]


@contextmanager
def session_scope(settings: Settings) -> Iterator[Session]:
    factory = get_session_factory(settings)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
