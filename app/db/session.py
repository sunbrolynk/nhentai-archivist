"""The SQLite engine: WAL, synchronous NORMAL and a single connection, so one writer."""

# Standard library
import sqlite3
from pathlib import Path
from typing import Any

# Third party
from sqlalchemy import URL, Connection, Engine, create_engine, event


def _on_connect(dbapi_connection: sqlite3.Connection, _record: Any) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()


def _on_begin(connection: Connection) -> None:
    # An explicit BEGIN also wraps DDL, so the baseline migration is all or nothing.
    connection.exec_driver_sql("BEGIN")


def make_engine(path: Path) -> Engine:
    """Open the database at path. Foreign keys stay off, as in the Rust writes."""
    # URL.create keeps the path literal; a "sqlite:///" string would parse "?" and "%XX" in it.
    url = URL.create("sqlite", database=str(path))
    engine = create_engine(url, pool_size=1, max_overflow=0)
    event.listen(engine, "connect", _on_connect)
    event.listen(engine, "begin", _on_begin)
    return engine
