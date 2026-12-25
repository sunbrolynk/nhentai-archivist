# Changelog

All notable changes to this project are recorded here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

History before this fork lives in the upstream projects and is not reconstructed here.

## [Unreleased]

## [0.1.0] - 2026-12-24

### Added

- **Downloads and the cbz library.** `python -m app.cli download` with `--ids`, `--downloadme` or `--tags` downloads each gallery's pages and builds the same `{id} {title}.cbz` with `ComicInfo.xml` the Rust version made, in the same `LIBRARY_SPLIT` folders, so new files sit next to an existing library.
- **A gallery already in the library is never downloaded twice.** Any `{id} *.cbz` in its folder counts, even if the title on nhentai or the naming rules have changed since.

- **nhentai API key support.** Set `NHENTAI_API_KEY` to use your own key and the higher limits that come with it. If nhentai asks for a key or refuses one, the run stops with a message saying so, and a request blocked by nhentai's protection is reported as a block, not as a key problem.

### Changed

- **`ComicInfo.xml` leaves out `Translator` when there is no scanlator**, instead of sometimes writing an empty element.
- **New cbz files use the system's default permissions** instead of being readable and writable by every user. If a reader such as Komga runs as a different user and can no longer open new files, give it access through a shared group or set the umask of the account that runs the app.
- **`DOWNLOAD_WORKERS` must be between 1 and 16.** Any other value stops the run with a message naming the setting.
- **Each page gets 3 tries across the image servers instead of every server over 5 rounds.** A gallery with a broken page now fails in seconds instead of minutes, and a page the servers answer with 404 fails at once. When an image server says it is overloaded or rate limited, every download waits out that pause together instead of each worker hammering it. If a gallery fails, run it again; pages already downloaded are kept.
- **`LIBRARY_PATH` always means the folder itself, with or without a trailing slash.** The old version glued the file name onto the setting, so `LIBRARY_PATH=/library` put files like `/library300000 title.cbz` next to the folder instead of in it. If you had that, move those files into the folder before you run a download, or they get downloaded again. A warning names them when it finds any.
- **Ctrl+C stops a download right away** with exit code 130. Pages that were still queued are dropped and the ones already downloading finish.

- **Rewritten in Python.** The metadata side now runs as `python -m app.cli metadata` with `--ids`, `--downloadme` or `--tags`, and fills the same database the Rust version used. An existing `db.sqlite` is adopted with only one small bookkeeping table added, and the Rust version can still open a database this one has written. A database whose schema does not match the Rust version exactly is refused, and the database file is left untouched.
- **Stricter with bad data from nhentai.** A gallery with a missing or malformed field is skipped with a clear message instead of being saved with guessed values.
- **Clear errors instead of silent ones.** Rate limits back off for a short, fixed time and then stop with a message. A run exits with an error when any gallery failed, the run had to stop early or a search was cut off; galleries nhentai no longer has are reported but are not failures.
- **No config file needed.** Without `./config/.env` the app now runs on the defaults instead of writing a default file and stopping.
- **Logs go to the console only.** The app writes no dated log files under `./log/`.
- **The blacklist is on by default.** If your config leaves out `DONTDOWNLOADME_FILEPATH`, the app now reads `./config/dontdownloadme.txt` when that file exists. The Rust version skipped the blacklist entirely in that case, so if you kept ids in that file without meaning them to apply, empty it or point the key somewhere else.
- **Config problems stop with a message.** A `config/.env` that is not UTF-8 (for example saved by Notepad as ANSI), a folder in its place, a file that cannot be read or a path setting that cannot be resolved ends the run with a line naming the problem instead of a crash.

### Fixed

- **No more empty or half-downloaded pages.** A new page is checked for its full size and a real image header before it is used. A page left by an earlier run is reused only if it has a real image header and a complete ending; otherwise it is downloaded again. A gallery with a missing page fails without writing a cbz.
- **`CIRCUMVENT_LOAD_BALANCER` works.** It used to fail every page with "status code 200 OK".
- **A finished cbz is never overwritten**, and only the files the app wrote are cleaned up afterwards.

- **`downloadme.txt` and `dontdownloadme.txt` saved by Windows Notepad.** A file saved as UTF-8 with a BOM no longer loses its first id, so the first gallery in a blacklist is respected.

### Removed

- **The Rust app, the old Dockerfile and docker-compose file.** They are kept under the `rust-reference` tag. Docker comes back in a later release.
- **The `USER_AGENT`, `COOKIE`, `CF_CLEARANCE` and `CSRFTOKEN` settings.** The new API does not need them; old config files that still set them keep working and get a one-line notice.

### Security

- **The nhentai API key is only ever sent to the nhentai API**, never to the image servers.
