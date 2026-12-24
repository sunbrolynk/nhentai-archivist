"""Open the database: create it, upgrade it, or adopt an existing Rust one.

A Rust database is adopted only when it is exactly the Rust 3.0.0 schema with a clean
sqlx history; anything else is refused with the file untouched, because stamping a drifted schema
would hide the drift from every later migration.
"""

# Standard library
import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal

# Third party
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine

# Internal
from app.db.rust_schema import (
    SQLX_CHECKSUM,
    SQLX_DESCRIPTION,
    SQLX_VERSION,
    TABLE_NAMES,
    TABLES_DDL,
)
from app.db.session import make_engine

log = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
BASELINE_REVISION = "0001"
DbState = Literal["fresh", "alembic", "rust"]
Pragma = Literal["table_info", "foreign_key_list"]
_PRAGMA_QUERIES: dict[Pragma, str] = {
    "table_info": "SELECT * FROM pragma_table_info(?)",
    "foreign_key_list": "SELECT * FROM pragma_foreign_key_list(?)",
}


class DatabaseError(Exception):
    """The database cannot be opened, adopted or upgraded."""


def _alembic_config(connection: Connection) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.attributes["connection"] = connection
    return config


def _pragma(conn: sqlite3.Connection, pragma: Pragma, table: str) -> list[tuple[object, ...]]:
    return conn.execute(_PRAGMA_QUERIES[pragma], (table,)).fetchall()


def _rust_mismatch(conn: sqlite3.Connection, tables: set[str]) -> str | None:
    """Say why conn is not an untouched Rust 3.0.0 database, or None when it is one."""
    if tables != {"_sqlx_migrations", *TABLE_NAMES}:
        return f"it has tables {sorted(tables)}, not the Rust set"
    history = conn.execute(
        "SELECT version, description, success, checksum FROM _sqlx_migrations"
    ).fetchall()
    if history != [(SQLX_VERSION, SQLX_DESCRIPTION, 1, SQLX_CHECKSUM)]:
        return "its _sqlx_migrations history is not exactly the Rust 3.0.0 migration"
    with closing(sqlite3.connect(":memory:")) as expected:
        for ddl in TABLES_DDL:
            expected.execute(ddl)
        for table in TABLE_NAMES:
            for pragma in _PRAGMA_QUERIES:
                if _pragma(conn, pragma, table) != _pragma(expected, pragma, table):
                    return f"table {table} differs from the Rust schema"
    return None


def inspect_database(path: Path) -> DbState:
    """Classify the file at path without writing to it; raise if it cannot be adopted.

    The read-only open can still create -shm and -wal sidecars beside a WAL database.
    """
    if not path.exists() or path.stat().st_size == 0:
        return "fresh"
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            tables = {
                name
                for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if "alembic_version" in tables:
                return "alembic"
            if not tables:
                return "fresh"
            problem = _rust_mismatch(conn, tables)
    except sqlite3.Error as error:
        raise DatabaseError(f"{path} could not be read as SQLite: {error}") from error
    if problem:
        raise DatabaseError(
            f"{path} is not a database this app can adopt: {problem}. "
            "The database file was left untouched."
        )
    return "rust"


def prepare_database(path: Path) -> Engine:
    """Return an engine for path after creating, adopting or upgrading the schema."""
    log.info("database prepare start path=%s", path)
    try:
        state = inspect_database(path)
        path.parent.mkdir(parents=True, exist_ok=True)
    except (DatabaseError, OSError) as error:
        log.error(
            "database prepare failed path=%s error_type=%s error=%s",
            path,
            type(error).__name__,
            error,
        )
        if isinstance(error, DatabaseError):
            raise
        raise DatabaseError(f"{path} could not be prepared: {error}") from error
    engine = make_engine(path)
    try:
        with engine.begin() as connection:
            config = _alembic_config(connection)
            if state == "rust":
                command.stamp(config, BASELINE_REVISION)
            command.upgrade(config, "head")
    except Exception as error:
        engine.dispose()
        log.error(
            "database prepare failed path=%s state=%s error_type=%s error=%s",
            path,
            state,
            type(error).__name__,
            error,
        )
        raise DatabaseError(f"{path} could not be prepared: {error}") from error
    log.info("database prepare done path=%s state=%s", path, state)
    return engine
