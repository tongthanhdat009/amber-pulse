import sys
from contextlib import contextmanager
from pathlib import Path
from threading import Lock

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, event, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.pool import StaticPool
from sqlmodel import create_engine

from app.config import ROOT, Settings

MIGRATION_LOCK_ID = 67442001
SYNC_LOCK_ID = 67442002
local_locks = {key: Lock() for key in (MIGRATION_LOCK_ID, SYNC_LOCK_ID)}


class Busy(Exception):
    pass


def _in_memory(url: URL) -> bool:
    return url.database in (None, "", ":memory:") or (
        url.query.get("uri") == "true"
        and (url.database == "file::memory:" or url.query.get("mode") == "memory")
    )


def database(settings: Settings) -> Engine:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    url = settings.database_url or f"sqlite:///{settings.data_dir / 'state.db'}"
    if not url.startswith("sqlite"):
        return create_engine(url, pool_pre_ping=True, hide_parameters=True)
    sqlite_url = make_url(url)
    options = {}
    if _in_memory(sqlite_url):
        options["poolclass"] = StaticPool
    elif not sqlite_url.query.get("uri"):
        sqlite_url = sqlite_url.set(database=str(Path(sqlite_url.database).resolve()))
    engine = create_engine(
        sqlite_url, connect_args={"check_same_thread": False}, **options
    )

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
    elif _in_memory(engine.url):
        mutex = local_locks[key]
        if not mutex.acquire(blocking=blocking):
            raise Busy
        try:
            yield
        finally:
            mutex.release()
    else:
        if engine.url.query.get("uri"):
            with engine.connect() as connection:
                db_path = Path(
                    connection.exec_driver_sql("PRAGMA database_list").first().file
                ).resolve()
        else:
            db_path = Path(engine.url.database).resolve()
        lock_name = "migrate.lock" if blocking else "sync.lock"
        if db_path.name != "state.db":
            lock_name = f"{db_path.name}.{lock_name}"
        path = db_path.with_name(lock_name)
        with path.open("a+b") as handle:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
                try:
                    msvcrt.locking(handle.fileno(), mode, 1)
                except PermissionError as error:
                    if blocking:
                        raise
                    raise Busy from error
                try:
                    yield
                finally:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                mode = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
                try:
                    fcntl.flock(handle.fileno(), mode)
                except BlockingIOError as error:
                    raise Busy from error
                yield


def migrate(engine: Engine):
    config = Config(str(ROOT / "backend/alembic.ini"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
