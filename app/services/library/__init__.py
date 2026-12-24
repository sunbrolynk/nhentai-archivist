"""The cbz library: page downloads, ComicInfo.xml and the archive layout Rust used."""


class LibraryError(Exception):
    """A gallery could not be archived; no cbz was written under its final name."""
