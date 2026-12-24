"""The Rust version's schema (its 001_3.0.0.sql) and sqlx bookkeeping, frozen.

The text is byte for byte what Rust stored in sqlite_master, so a database created
here and one created by Rust are indistinguishable to either app.
"""

SQLX_MIGRATIONS_DDL = """CREATE TABLE _sqlx_migrations (
    version BIGINT PRIMARY KEY,
    description TEXT NOT NULL,
    installed_on TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    success BOOLEAN NOT NULL,
    checksum BLOB NOT NULL,
    execution_time BIGINT NOT NULL
)"""

TABLES_DDL = (
    """CREATE TABLE Hentai
(
    id INTEGER NOT NULL,
    cover_type TEXT NOT NULL,
    media_id INTEGER NOT NULL,
    num_favorites INTEGER NOT NULL,
    num_pages INTEGER NOT NULL,
    page_types TEXT NOT NULL,
    scanlator TEXT,
    title_english TEXT,
    title_japanese TEXT,
    title_pretty TEXT,
    upload_date TEXT NOT NULL,
    PRIMARY KEY(id)
)""",
    """CREATE TABLE Tag
(
    id INTEGER NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    url TEXT NOT NULL,
    PRIMARY KEY(id)
)""",
    """CREATE TABLE Hentai_Tag
(
    hentai_id INTEGER NOT NULL,
    tag_id INTEGER NOT NULL,
    PRIMARY KEY(hentai_id, tag_id),
    FOREIGN KEY(hentai_id) REFERENCES Hentai(id),
    FOREIGN KEY(tag_id) REFERENCES Tag(id)
)""",
)

TABLE_NAMES = ("Hentai", "Tag", "Hentai_Tag")
SQLX_VERSION = 1
SQLX_DESCRIPTION = "3.0.0"
# SHA-384 of the raw 001_3.0.0.sql file; sqlx refuses to start if this differs.
SQLX_CHECKSUM = bytes.fromhex(
    "f67876d797c7c8ea81610dde383d657903000dc3783f22faf1945b131be8ab83"
    "89a5509cdfa265546cc6e30d64496e66"
)
