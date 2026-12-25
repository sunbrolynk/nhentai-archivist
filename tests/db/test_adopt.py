# Standard library
import logging
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

# Third party
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import SQLAlchemyError

# Internal
from app.db import rust_schema
from app.db.adopt import (
    BASELINE_REVISION,
    MIGRATIONS_DIR,
    DatabaseError,
    inspect_database,
    prepare_database,
)
from app.db.rust_schema import SQLX_CHECKSUM, TABLE_NAMES
from tests.conftest import build_rust_db, rows, schema

ALL_ROWS = [f"SELECT * FROM {table} ORDER BY rowid" for table in ("_sqlx_migrations", *TABLE_NAMES)]


def prepare(path: Path) -> None:
    prepare_database(path).dispose()


def without_alembic(entries: list[tuple[object, ...]]) -> list[tuple[object, ...]]:
    return [entry for entry in entries if entry[2] != "alembic_version"]


def data(path: Path) -> list[list[tuple[object, ...]]]:
    return [rows(path, sql) for sql in ALL_ROWS]


def execute(path: Path, *statements: str) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        for statement in statements:
            conn.execute(statement)


def test_fresh_db_has_the_rust_schema_byte_for_byte_and_the_sqlx_row(tmp_path: Path) -> None:
    fresh = tmp_path / "new" / "db.sqlite"
    prepare(fresh)
    rust = build_rust_db(tmp_path / "rust.sqlite")
    assert without_alembic(schema(fresh)) == schema(rust)
    assert rows(fresh, "SELECT version_num FROM alembic_version") == [(BASELINE_REVISION,)]
    sqlx = "SELECT version, description, success, checksum FROM _sqlx_migrations"
    assert rows(fresh, sqlx) == rows(rust, sqlx) == [(1, "3.0.0", 1, SQLX_CHECKSUM)]
    assert rows(fresh, "SELECT count(*) FROM Hentai") == [(0,)]
    assert inspect_database(fresh) == "alembic"


def test_fresh_db_is_one_the_rust_adoption_check_would_accept(tmp_path: Path) -> None:
    # Dropping alembic_version leaves what Rust would see: it must pass as a clean Rust DB.
    fresh = tmp_path / "db.sqlite"
    prepare(fresh)
    execute(fresh, "DROP TABLE alembic_version")
    assert inspect_database(fresh) == "rust"


@pytest.mark.parametrize("make", [lambda p: None, lambda p: p.touch()], ids=["missing", "empty"])
def test_missing_or_empty_file_counts_as_fresh(
    tmp_path: Path, make: Callable[[Path], object]
) -> None:
    path = tmp_path / "db.sqlite"
    make(path)
    assert inspect_database(path) == "fresh"
    prepare(path)
    assert inspect_database(path) == "alembic"


def test_rust_db_is_stamped_and_no_table_or_row_changes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.db.adopt")
    path = build_rust_db(tmp_path / "db.sqlite")
    reference = build_rust_db(tmp_path / "reference.sqlite")
    assert inspect_database(path) == "rust"
    prepare(path)
    assert without_alembic(schema(path)) == schema(reference)
    assert data(path) == data(reference)
    assert data(path)[0][0][2] == "2026-11-19 00:17:48"  # Rust's install time, untouched
    assert rows(path, "SELECT version_num FROM alembic_version") == [(BASELINE_REVISION,)]
    assert "state=rust" in caplog.text


def relinked(tag_fk: str) -> tuple[str, ...]:
    """Rebuild Hentai_Tag with the same columns but another tag_id foreign key."""
    tail = f",\n    {tag_fk}" if tag_fk else ""
    return (
        "CREATE TABLE old_links AS SELECT * FROM Hentai_Tag",
        "DROP TABLE Hentai_Tag",
        "CREATE TABLE Hentai_Tag (hentai_id INTEGER NOT NULL, tag_id INTEGER NOT NULL, "
        f"PRIMARY KEY(hentai_id, tag_id), FOREIGN KEY(hentai_id) REFERENCES Hentai(id){tail})",
        "INSERT INTO Hentai_Tag SELECT * FROM old_links",
        "DROP TABLE old_links",
    )


DRIFT: dict[str, tuple[str, ...]] = {
    "failed sqlx row": ("UPDATE _sqlx_migrations SET success = 0",),
    "other checksum": ("UPDATE _sqlx_migrations SET checksum = X'00'",),
    "other description": ("UPDATE _sqlx_migrations SET description = '3.0.1'",),
    "later sqlx version": (
        "INSERT INTO _sqlx_migrations VALUES (2, 'x', '2026-01-01', 1, X'00', 1)",
    ),
    "empty sqlx history": ("DELETE FROM _sqlx_migrations",),
    "extra column": ("ALTER TABLE Hentai ADD COLUMN extra TEXT",),
    "missing column": ("ALTER TABLE Tag DROP COLUMN url",),
    "extra table": ("CREATE TABLE Other (x INTEGER)",),
    "missing table": ("DROP TABLE Hentai_Tag",),
    "other foreign key action": relinked(
        "FOREIGN KEY(tag_id) REFERENCES Tag(id) ON DELETE CASCADE"
    ),
    "foreign key dropped": relinked(""),
}


@pytest.mark.parametrize("statements", DRIFT.values(), ids=DRIFT.keys())
def test_drifted_rust_db_is_refused_and_left_byte_identical(
    tmp_path: Path, statements: tuple[str, ...]
) -> None:
    path = build_rust_db(tmp_path / "db.sqlite")
    execute(path, *statements)
    before = path.read_bytes()
    with pytest.raises(DatabaseError) as caught:
        prepare(path)
    assert str(caught.value).endswith("The database file was left untouched.")
    assert "is not a database this app can adopt" in str(caught.value)
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["db.sqlite"]


def test_a_file_that_is_not_sqlite_is_refused_and_left_byte_identical(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    path.write_bytes(b"not a database, just some bytes\n" * 200)
    before = path.read_bytes()
    with pytest.raises(DatabaseError, match="could not be read as SQLite") as caught:
        prepare(path)
    assert isinstance(caught.value.__cause__, sqlite3.DatabaseError)
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["db.sqlite"]


def test_db_already_at_head_just_upgrades_and_skips_the_rust_check(tmp_path: Path) -> None:
    path = tmp_path / "db.sqlite"
    prepare(path)
    execute(
        path,
        "INSERT INTO Tag VALUES (1, 'n', 'tag', '/tag/n/')",
        # An additive column a later migration might bring: refused on a Rust DB, fine here.
        "ALTER TABLE Hentai ADD COLUMN extra TEXT",
    )
    before = (schema(path), data(path))
    prepare(path)
    assert (schema(path), data(path)) == before

    rust = build_rust_db(tmp_path / "rust.sqlite")
    execute(rust, "ALTER TABLE Hentai ADD COLUMN extra TEXT")
    with pytest.raises(DatabaseError):
        prepare(rust)


def test_a_failing_baseline_leaves_no_half_built_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rust_schema, "TABLES_DDL", (*rust_schema.TABLES_DDL, "CREATE TABLE ("))
    path = tmp_path / "db.sqlite"
    with pytest.raises(DatabaseError, match="could not be prepared") as caught:
        prepare(path)
    assert isinstance(caught.value.__cause__, SQLAlchemyError)
    assert rows(path, "SELECT name FROM sqlite_master") == []
    monkeypatch.undo()
    prepare(path)
    assert inspect_database(path) == "alembic"


@pytest.mark.parametrize(
    "dirs",
    [("a%20b",), ("q?x",), ("h#y",), ("a%20b", "q?x", "h#y")],
    ids=["percent", "question", "hash", "all"],
)
def test_a_path_with_url_characters_is_used_literally_by_check_and_engine(
    tmp_path: Path, dirs: tuple[str, ...]
) -> None:
    path = tmp_path.joinpath(*dirs, "db.sqlite")
    prepare(path)
    assert path.is_file()
    assert inspect_database(path) == "alembic"
    execute(path, "INSERT INTO Tag VALUES (1, 'n', 'tag', '/tag/n/')")
    prepare(path)
    assert rows(path, "SELECT id FROM Tag") == [(1,)]
    literal = "/".join(dirs)
    allowed = {f"{literal}/db.sqlite{suffix}" for suffix in ("", "-wal", "-shm")}
    created = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()}
    assert created <= allowed
    assert not (tmp_path / "a b").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == [dirs[0]]


def test_a_parent_that_is_a_file_fails_with_the_os_error_as_cause(tmp_path: Path) -> None:
    (tmp_path / "not-a-dir").write_text("x")
    with pytest.raises(DatabaseError, match="could not be prepared") as caught:
        prepare(tmp_path / "not-a-dir" / "db.sqlite")
    assert isinstance(caught.value.__cause__, OSError)
    prepare(tmp_path / "a-dir" / "db.sqlite")


def test_inspection_opens_the_database_read_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = build_rust_db(tmp_path / "db.sqlite")
    before = path.read_bytes()
    real_connect = sqlite3.connect
    write_attempts: list[str] = []

    def spying_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = real_connect(*args, **kwargs)
        if kwargs.get("uri"):
            try:
                conn.execute("CREATE TABLE probe (x INTEGER)")
                write_attempts.append("written")
            except sqlite3.OperationalError as error:
                write_attempts.append(str(error))
        return conn

    monkeypatch.setattr("app.db.adopt.sqlite3.connect", spying_connect)
    assert inspect_database(path) == "rust"
    assert write_attempts == ["attempt to write a readonly database"]
    assert path.read_bytes() == before


def rust_db_in_wal(tmp_path: Path, *drift: str) -> Path:
    """A Rust DB as the Rust app leaves it: WAL mode, with committed pages still in -wal."""
    source = build_rust_db(tmp_path / "source.sqlite")
    target = tmp_path / "lib" / "db.sqlite"
    target.parent.mkdir()
    holder = sqlite3.connect(source)
    try:
        holder.execute("PRAGMA journal_mode=WAL")
        holder.execute("PRAGMA wal_autocheckpoint=0")
        churn = (
            "INSERT INTO Tag VALUES (999999, 'x', 'tag', '/x/')",
            "DELETE FROM Tag WHERE id = 999999",
        )
        for statement in (*churn, *drift):
            holder.execute(statement)
        holder.commit()
        # Copied while still open, so -wal holds pages the main file does not have yet.
        shutil.copy(source, target)
        shutil.copy(f"{source}-wal", f"{target}-wal")
    finally:
        holder.close()
    assert Path(f"{target}-wal").stat().st_size > 0
    return target


def test_a_rust_db_in_wal_mode_with_a_leftover_wal_is_adopted(tmp_path: Path) -> None:
    path = rust_db_in_wal(tmp_path)
    reference = build_rust_db(tmp_path / "reference.sqlite")
    assert inspect_database(path) == "rust"
    prepare(path)
    assert without_alembic(schema(path)) == schema(reference)
    assert data(path) == data(reference)
    assert rows(path, "SELECT version_num FROM alembic_version") == [(BASELINE_REVISION,)]


def test_a_drifted_rust_db_in_wal_mode_is_refused_with_its_files_byte_identical(
    tmp_path: Path,
) -> None:
    # The drift lives only in the -wal file, so a check that ignored it would adopt.
    path = rust_db_in_wal(tmp_path, "ALTER TABLE Hentai ADD COLUMN extra TEXT")
    wal = Path(f"{path}-wal")
    main_only = Path(shutil.copy(path, tmp_path / "main-only.sqlite"))
    assert "extra" not in [c[1] for c in rows(main_only, "PRAGMA table_info(Hentai)")]
    before = (path.read_bytes(), wal.read_bytes())
    with pytest.raises(DatabaseError, match="table Hentai differs"):
        prepare(path)
    assert (path.read_bytes(), wal.read_bytes()) == before


def test_migrations_refuse_to_run_outside_the_app(tmp_path: Path) -> None:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'db.sqlite'}")
    with pytest.raises(RuntimeError, match="python -m app.cli"):
        command.upgrade(config, "head")
    assert not (tmp_path / "db.sqlite").exists()


def test_a_refused_database_is_logged_with_its_path(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "db.sqlite"
    path.write_bytes(b"not a database, just some bytes\n" * 200)
    with pytest.raises(DatabaseError):
        prepare(path)
    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert record.getMessage().startswith(
        f"database prepare failed path={path} error_type=DatabaseError error={path} could not"
    )


def test_a_failed_migration_is_logged_with_its_path_and_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken_upgrade(config: Config, revision: str) -> None:
        raise RuntimeError("migration broke")

    monkeypatch.setattr("app.db.adopt.command.upgrade", broken_upgrade)
    path = build_rust_db(tmp_path / "db.sqlite")
    with pytest.raises(DatabaseError, match="could not be prepared: migration broke"):
        prepare(path)
    [record] = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert record.getMessage() == (
        f"database prepare failed path={path} state=rust error_type=RuntimeError "
        "error=migration broke"
    )
