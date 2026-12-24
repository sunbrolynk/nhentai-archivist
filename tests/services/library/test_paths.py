# Standard library
import errno
import logging
import os
from pathlib import Path

# Third party
import pytest

# Internal
from app.services.library import LibraryError
from app.services.library.paths import (
    cbz_name,
    contained_folder,
    existing_cbz,
    split_folder,
    warn_rust_files_beside,
    work_folder,
)
from tests.conftest import FIXTURES

# English titles of the baseline galleries, as stored in the Rust database.
BASELINE_TITLES = {
    300000: "(C97) [bolze. (Maru Mikan)] Shousho no Shoujo to Himitsu no Oshigoto "
    "(Ryza no Atelier)",
    500000: "(C102) [Clochette (Sakura Yuki)] Konpou Shoujo Yuuka - Packaging Girl Series -  "
    "Yuuka (Blue Archive)",
    698330: "[Nabochi] Ane ni Natta Ani ga Yuuwaku Shite kita node - "
    "变成姐姐的哥哥来诱惑我了 [Chinese]",
}
# 255 - len("1 .cbz"): the title bytes that fit next to gallery id 1.
BUDGET = 249


def title_of(name: str) -> str:
    return name.removeprefix("1 ").removesuffix(".cbz")


def test_baseline_titles_give_the_rust_file_names_byte_for_byte() -> None:
    rust_names = (FIXTURES / "baseline" / "filenames.txt").read_text(encoding="utf-8").split("\n")
    names = [cbz_name(gid, title) for gid, title in BASELINE_TITLES.items()]
    assert names == [name for name in rust_names if name]
    assert cbz_name(300000, BASELINE_TITLES[300000] + ":") == names[0]
    assert cbz_name(300000, BASELINE_TITLES[300000] + ".") != names[0]


def test_the_rust_forbidden_characters_are_removed_and_nothing_else_visible() -> None:
    assert cbz_name(1, 'a\\b/c:d*e?f"g<h>i|j\tk\nl') == "1 abcdefghijkl.cbz"
    kept = "x~ .,;'!@#$%^&()[]{}+=-_`\xa0\u2028\u202f\u2070\u3000漢"
    assert cbz_name(1, kept) == f"1 {kept}.cbz"


@pytest.mark.parametrize(
    "char",
    [
        "\x00",
        "\x01",
        "\r",
        "\x1b",
        "\x1f",
        "\x7f",
        "\x80",
        "\x9f",
        "\u202a",
        "\u202e",
        "\u2066",
        "\u2069",
    ],
)
def test_control_and_bidi_override_characters_are_removed(char: str) -> None:
    assert cbz_name(1, f"a{char}b") == "1 ab.cbz"


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("CON", "1 CON.cbz"),
        ("..", "1 ...cbz"),
        ("a. ", "1 a. .cbz"),
        ("../../x", "1 ....x.cbz"),
        ("..\\..\\x", "1 ....x.cbz"),
        ("a\x00b", "1 ab.cbz"),
        ("a\r\nb", "1 ab.cbz"),
        ("", "1 .cbz"),
        ('/\\:*?"<>|', "1 .cbz"),
    ],
)
def test_hostile_titles_still_give_one_plain_name_in_the_folder(title: str, name: str) -> None:
    assert cbz_name(1, title) == name
    assert name == os.path.basename(name)
    assert not set(name) & {"/", "\\", "\x00"}


def test_characters_are_removed_before_the_title_is_cut_to_255_bytes() -> None:
    name = cbz_name(1, ":" * 100 + "a" * 300)
    assert name == "1 " + "a" * BUDGET + ".cbz"
    assert len(name.encode()) == 255


def test_a_name_of_exactly_255_bytes_is_kept_whole_and_one_byte_more_is_cut() -> None:
    assert cbz_name(1, "a" * BUDGET) == "1 " + "a" * BUDGET + ".cbz"
    assert cbz_name(1, "a" * (BUDGET + 1)) == "1 " + "a" * BUDGET + ".cbz"


@pytest.mark.parametrize(
    ("title", "kept"),
    [
        # A three-byte character that would cross the limit is dropped whole.
        ("漢" * 100, "漢" * 83),
        ("a" * 248 + "漢", "a" * 248),
        # e + combining acute: the base goes with its mark.
        ("a" * 248 + "e\u0301", "a" * 248),
        # Family emoji: man ZWJ woman ZWJ girl, cut after the first ZWJ.
        ("a" * 241 + "\U0001f468\u200d\U0001f469\u200d\U0001f467", "a" * 241),
        # Heart + variation selector 16.
        ("a" * 245 + "\u2764\ufe0f", "a" * 245),
        # Thumbs up + medium skin tone.
        ("a" * 242 + "\U0001f44d\U0001f3fd", "a" * 242),
        # Ideographic variation selector (supplementary plane).
        ("a" * 245 + "葛\U000e0100", "a" * 245),
        # Japan flag: two regional indicators, cut between them.
        ("a" * 243 + "\U0001f1ef\U0001f1f5", "a" * 243),
        # England: black flag + tag letters + cancel tag, cut inside the tags.
        (
            "a" * 230 + "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f",
            "a" * 230,
        ),
        # Three indicators then one: pairs are AJ and PS, so the cut inside PS keeps AJ.
        (
            "a" * 235 + "\U0001f1e6\U0001f1ef\U0001f1f5\U0001f1f8",
            "a" * 235 + "\U0001f1e6\U0001f1ef",
        ),
        # An odd run: AJ is a flag and the lone P after it may be cut off.
        ("a" * 239 + "\U0001f1e6\U0001f1ef\U0001f1f5", "a" * 239 + "\U0001f1e6\U0001f1ef"),
    ],
)
def test_truncation_never_splits_a_character_or_its_cluster(title: str, kept: str) -> None:
    name = cbz_name(1, title)
    assert title_of(name) == kept
    assert len(name.encode()) <= 255


@pytest.mark.parametrize(
    "cluster",
    [
        "e\u0301",
        "\U0001f468\u200d\U0001f469\u200d\U0001f467",
        "\u2764\ufe0f",
        "\U0001f44d\U0001f3fd",
        "\U0001f1ef\U0001f1f5",
        "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f",
    ],
)
def test_clusters_that_fit_are_kept_whole(cluster: str) -> None:
    assert cbz_name(1, "a" * 10 + cluster) == f"1 {'a' * 10}{cluster}.cbz"


def test_an_id_too_long_for_any_name_is_an_error_not_a_bad_name() -> None:
    with pytest.raises(LibraryError, match="no safe file name"):
        cbz_name(int("9" * 260), "")
    assert cbz_name(int("9" * 200), "") == "9" * 200 + " .cbz"


@pytest.mark.parametrize(
    ("split", "folder"),
    [
        (0, "."),
        (1, "300000"),
        (100, "300000~300099"),
        (1000, "698000~698999"),
        (7, "299999~300005"),
        (300001, "0~300000"),
    ],
)
def test_library_split_folders_follow_the_rust_layout(split: int, folder: str) -> None:
    library = Path("/library")
    assert split_folder(library, 698330 if split == 1000 else 300000, split) == (library / folder)


def test_a_split_folder_is_created_inside_the_library(tmp_path: Path) -> None:
    folder = contained_folder(tmp_path, tmp_path / "300000~300099")
    assert folder.is_dir()
    inside = tmp_path / "elsewhere-inside"
    inside.mkdir()
    (tmp_path / "linked").symlink_to(inside)
    assert contained_folder(tmp_path, tmp_path / "linked") == tmp_path / "linked"


def test_a_symlink_in_the_library_that_leads_outside_is_refused(tmp_path: Path) -> None:
    library, outside = tmp_path / "library", tmp_path / "outside"
    library.mkdir()
    outside.mkdir()
    (library / "300000~300099").symlink_to(outside)
    for folder in (library / "300000~300099", library / "300000~300099" / "a" / "b"):
        with pytest.raises(LibraryError, match="leads outside the library"):
            contained_folder(library, folder)
    assert list(outside.iterdir()) == []
    contained_folder(library, library / "real" / "a" / "b")
    assert (library / "real" / "a" / "b").is_dir()


def test_the_work_folder_is_a_plain_folder_named_by_id(tmp_path: Path) -> None:
    assert work_folder(tmp_path, 300000) == tmp_path / "300000"
    assert (tmp_path / "300000").is_dir()
    assert work_folder(tmp_path, 300000) == tmp_path / "300000"


def test_a_work_folder_that_is_a_symlink_is_refused_even_inside_the_library(
    tmp_path: Path,
) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "300000").symlink_to(tmp_path / "real")
    with pytest.raises(LibraryError, match="not a plain folder"):
        work_folder(tmp_path, 300000)
    (tmp_path / "500000").symlink_to(tmp_path.parent)
    with pytest.raises(LibraryError, match="leads outside the library"):
        work_folder(tmp_path, 500000)


def test_a_work_folder_that_is_a_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / "300000").write_bytes(b"not a folder")
    with pytest.raises(FileExistsError):
        work_folder(tmp_path, 300000)
    assert (tmp_path / "300000").read_bytes() == b"not a folder"


def test_any_cbz_with_the_exact_id_prefix_counts_as_already_downloaded(tmp_path: Path) -> None:
    for name in (
        "3000001 x.cbz",
        "1300000 x.cbz",
        "300000.cbz",
        "300000 x.cbz.part",
        "300000 x.zip",
        "300000x.cbz",
        "300000 x.temp",
    ):
        (tmp_path / name).write_bytes(b"")
    (tmp_path / "300000").mkdir()
    assert existing_cbz(tmp_path, 300000) is None
    (tmp_path / "300000 other title.cbz").write_bytes(b"old")
    assert existing_cbz(tmp_path, 300000) == tmp_path / "300000 other title.cbz"


@pytest.mark.parametrize("kind", ["directory", "dangling symlink", "symlink to a folder"])
def test_a_matching_name_that_is_not_a_cbz_file_is_an_error(tmp_path: Path, kind: str) -> None:
    match = tmp_path / "300000 x.cbz"
    if kind == "directory":
        match.mkdir()
    elif kind == "dangling symlink":
        match.symlink_to(tmp_path / "gone.cbz")
    else:
        (tmp_path / "folder").mkdir()
        match.symlink_to(tmp_path / "folder")
    with pytest.raises(FileExistsError, match="in the way and not a regular file") as caught:
        existing_cbz(tmp_path, 300000)
    assert caught.value.errno == errno.EEXIST
    assert caught.value.filename == str(match)


def test_a_symlink_to_a_cbz_file_counts_as_already_downloaded(tmp_path: Path) -> None:
    (tmp_path / "elsewhere.cbz").write_bytes(b"old")
    (tmp_path / "300000 x.cbz").symlink_to(tmp_path / "elsewhere.cbz")
    assert existing_cbz(tmp_path, 300000) == tmp_path / "300000 x.cbz"
    assert (tmp_path / "elsewhere.cbz").read_bytes() == b"old"


def test_a_split_folder_that_does_not_exist_yet_holds_no_cbz(tmp_path: Path) -> None:
    assert existing_cbz(tmp_path / "300000~300099", 300000) is None
    assert not (tmp_path / "300000~300099").exists()


@pytest.mark.parametrize(
    "stray", ["library300000 x.cbz", "library300000~300099", "library300000", "library7 .cbz"]
)
def test_rust_files_beside_a_slashless_library_path_raise_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, stray: str
) -> None:
    library = tmp_path / "library"
    library.mkdir()
    (tmp_path / stray).write_bytes(b"")
    warn_rust_files_beside(library)
    [record] = caplog.records
    assert record.levelno == logging.WARNING
    assert "found 1 galleries or folders beside the library" in record.getMessage()
    assert f"library={library} example={stray!r}" in record.getMessage()


@pytest.mark.parametrize(
    "neighbour",
    [
        "library",
        "libraryx300000 x.cbz",
        "library300000 x.zip",
        "other300000 x.cbz",
        "library 300000 x.cbz",
        "librar300000 x.cbz",
        "library300000~",
        "Library300000 x.cbz",
    ],
)
def test_no_warning_when_nothing_beside_the_library_looks_like_a_rust_gallery(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, neighbour: str
) -> None:
    library = tmp_path / "library"
    library.mkdir()
    if neighbour != "library":
        (tmp_path / neighbour).write_bytes(b"")
    (library / "300000 x.cbz").write_bytes(b"")
    with caplog.at_level(logging.DEBUG):
        warn_rust_files_beside(library)
    assert caplog.records == []


def test_an_unreadable_parent_folder_is_noted_not_fatal(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    parent = tmp_path / "parent"
    library = parent / "library"
    library.mkdir(parents=True)
    parent.chmod(0o300)
    try:
        if os.access(parent, os.R_OK):
            pytest.fail("running as root: the folder stays readable")
        with caplog.at_level(logging.INFO):
            warn_rust_files_beside(library)
    finally:
        parent.chmod(0o700)
    assert "folder beside the library not checked for Rust files reason=Permission denied" in (
        caplog.text
    )
    warn_rust_files_beside(Path("/"))
