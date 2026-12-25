# Test fixtures

Metadata only, never images.

- `baseline/run1-ids-db-dump.sql`: `sqlite3 .dump` of the database the Rust version (tag
  `rust-reference`) wrote for galleries 300000, 500000 and 698330.
- `baseline/001_3.0.0.sql`: the Rust schema file, byte for byte; its SHA-384 is the
  `_sqlx_migrations` checksum.
- `baseline/ci-300000.xml`, `ci-500000.xml`, `ci-698330.xml`: the ComicInfo.xml the Rust
  version put in each cbz, byte for byte (no trailing newline).
- `baseline/list-300000.txt`, `list-500000.txt`, `list-698330.txt`: `zipinfo` of those cbz
  files: entry names, order, compression and permissions.
- `baseline/filenames.txt`: the cbz file names the Rust version wrote for them.
- `nhentai/gallery-300000.json`, `gallery-500000.json`, `gallery-698330.json`: live
  `GET /api/v2/galleries/{id}` answers (300000 and 698330 from 2026-12-23, 500000 from
  2026-12-24), with the fields that differ from the Rust run set to the values it saw:
  `num_favorites` (300000: 1463, 500000: 3897, 698330: 67) and, on 698330, tag 138200
  `gender change` where the live answer had 30035 `gender bender`.
- `nhentai/search-page.json`, `search-empty.json` (`uploaded:<1d`), `gallery-not-found.json`:
  live answers from 2026-12-23, unedited.
