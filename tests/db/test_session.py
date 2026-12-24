# Standard library
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

# Third party
import pytest
from sqlalchemy import Connection, text

# Internal
from app.db.session import make_engine
from tests.conftest import rows


def test_connections_use_wal_normal_sync_and_foreign_keys_off(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    with closing(sqlite3.connect(path)) as plain:
        assert plain.execute("PRAGMA journal_mode").fetchone() == ("delete",)
    engine = make_engine(path)
    try:
        with engine.connect() as connection:
            pragma = connection.exec_driver_sql
            assert pragma("PRAGMA journal_mode").scalar() == "wal"
            assert pragma("PRAGMA synchronous").scalar() == 1  # NORMAL
            assert pragma("PRAGMA foreign_keys").scalar() == 0
    finally:
        engine.dispose()
    assert rows(path, "PRAGMA journal_mode") == [("wal",)]


def test_one_connection_only_so_a_second_checkout_waits_for_the_first(tmp_path: Path) -> None:
    engine = make_engine(tmp_path / "db.sqlite")
    second: list[Connection] = []
    try:
        first = engine.connect()
        waiter = threading.Thread(target=lambda: second.append(engine.connect()), daemon=True)
        waiter.start()
        waiter.join(timeout=0.5)
        assert waiter.is_alive() and second == []  # no second connection while one is out
        first.close()
        waiter.join(timeout=5)
        assert not waiter.is_alive() and len(second) == 1
        second[0].close()
    finally:
        engine.dispose()


def test_ddl_in_a_failed_transaction_is_rolled_back(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    engine = make_engine(path)
    try:
        with pytest.raises(RuntimeError), engine.begin() as connection:
            connection.execute(text("CREATE TABLE t (x INTEGER)"))
            raise RuntimeError("abort")
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE kept (x INTEGER)"))
    finally:
        engine.dispose()
    assert rows(path, "SELECT name FROM sqlite_master WHERE type = 'table'") == [("kept",)]
