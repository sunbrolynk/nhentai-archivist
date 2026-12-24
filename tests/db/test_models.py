# Standard library
import sqlite3
from contextlib import closing

# Third party
import pytest
from sqlalchemy import Integer, create_engine

# Internal
from app.db.models import Base, Hentai
from app.db.rust_schema import TABLE_NAMES, TABLES_DDL


def table_shapes(conn: sqlite3.Connection) -> dict[str, list[list[tuple[object, ...]]]]:
    return {
        table: [
            conn.execute(f"SELECT * FROM pragma_{pragma}(?)", (table,)).fetchall()
            for pragma in ("table_info", "foreign_key_list")
        ]
        for table in TABLE_NAMES
    }


def model_shapes() -> dict[str, list[list[tuple[object, ...]]]]:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    raw = engine.raw_connection()
    try:
        return table_shapes(raw.driver_connection)
    finally:
        raw.close()
        engine.dispose()


def rust_shapes() -> dict[str, list[list[tuple[object, ...]]]]:
    with closing(sqlite3.connect(":memory:")) as conn:
        for ddl in TABLES_DDL:
            conn.execute(ddl)
        return table_shapes(conn)


def test_models_name_the_rust_tables_exactly() -> None:
    assert set(Base.metadata.tables) == {"Hentai", "Tag", "Hentai_Tag"}


def test_models_match_the_rust_columns_types_nullability_keys_and_order() -> None:
    assert model_shapes() == rust_shapes()


def test_a_drifted_model_would_be_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    # The comparison above is only worth something if a one-column drift breaks it.
    column = Hentai.__table__.c.scanlator
    monkeypatch.setattr(column, "nullable", False)
    assert model_shapes() != rust_shapes()
    monkeypatch.setattr(column, "nullable", True)
    monkeypatch.setattr(column, "type", Integer())
    assert model_shapes() != rust_shapes()
