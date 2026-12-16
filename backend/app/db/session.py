import sys
from contextlib import contextmanager
from threading import Lock

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, event, text
from sqlalchemy.pool import StaticPool
from sqlmodel import create_engine

from app.config import ROOT, Settings

MIGRATION_LOCK_ID = 67442001
SYNC_LOCK_ID = 67442002
local_locks = {key: Lock() for key in (MIGRATION_LOCK_ID, SYNC_LOCK_ID)}


class Busy(Exception):
    pass


def database(settings: Settings) -> Engine:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    url = settings.database_url or f"sqlite:///{settings.data_dir / 'state.db'}"
    if not url.startswith("sqlite"):
        return create_engine(url, pool_pre_ping=True, hide_parameters=True)
    options = {"poolclass": StaticPool} if ":memory:" in url else {}
    engine = create_engine(url, connect_args={"check_same_thread": False}, **options)

    @event.listens_for(engine, "connect")
    def pragmas(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute("PRAGMA journal_mode=WAL")

    return engine


@contextmanager
def lock(engine: Engine, settings: Settings, key: int):
    blocking = key == MIGRATION_LOCK_ID
    if engine.dialect.name == "postgresql":
        with engine.connect() as connection:
            if blocking:
                connection.execute(text("SET LOCAL lock_timeout = '15s'"))
                connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": key})
            elif not connection.scalar(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": key}
            ):
                raise Busy
            connection.commit()
            try:
                yield
            finally:
                try:
                    connection.execute(
                        text("SELECT pg_advisory_unlock(:key)"), {"key": key}
                    )
                    connection.commit()
                except Exception:
                    connection.invalidate()
                    raise
    elif sys.platform == "win32" or engine.url.database == ":memory:":
        mutex = local_locks[key]
        if not mutex.acquire(blocking=blocking):
            raise Busy
        try:
            yield
        finally:
            mutex.release()
    else:
        import fcntl

        path = settings.data_dir / ("migrate.lock" if blocking else "sync.lock")
        with path.open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            except BlockingIOError as error:
                raise Busy from error
            yield


def migrate(engine: Engine):
    config = Config(str(ROOT / "backend/alembic.ini"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
