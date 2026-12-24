# Standard library
import hashlib
from pathlib import Path

# Internal
from app.db.rust_schema import SQLX_CHECKSUM, SQLX_MIGRATIONS_DDL, TABLE_NAMES, TABLES_DDL
from tests.conftest import FIXTURES, build_rust_db, rows

RUST_SCHEMA_FILE = FIXTURES / "baseline" / "001_3.0.0.sql"


def test_sqlx_checksum_is_the_sha384_of_the_rust_schema_file() -> None:
    assert SQLX_CHECKSUM == hashlib.sha384(RUST_SCHEMA_FILE.read_bytes()).digest()
    assert SQLX_CHECKSUM != hashlib.sha384(RUST_SCHEMA_FILE.read_bytes() + b"\n").digest()


def test_frozen_ddl_is_byte_for_byte_what_the_rust_db_stored(tmp_path: Path) -> None:
    stored = dict(
        rows(
            build_rust_db(tmp_path / "rust.sqlite"),
            "SELECT name, sql FROM sqlite_master WHERE type = 'table'",
        )
    )
    assert stored["_sqlx_migrations"] == SQLX_MIGRATIONS_DDL
    assert [stored[name] for name in TABLE_NAMES] == list(TABLES_DDL)
    assert set(stored) == {"_sqlx_migrations", *TABLE_NAMES}
