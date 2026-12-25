# Standard library
import errno
import logging
import os
import signal
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

# Third party
import httpx
import pytest

# Internal
from app.services.library import LibraryError, pages
from app.services.library.pages import Pause, download_pages, header_ok, page_name
from app.services.nhentai.client import ImageClient, ImageError
from tests.conftest import MAGIC, FakeCdn, FakeClock, ImagesFactory, image_bytes, image_response

CDN = ["https://i1.nhentai.net", "https://i2.nhentai.net", "https://i3.nhentai.net"]
MEDIA = 1563073


@pytest.fixture(autouse=True)
def servers_in_given_order(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """random.sample returns the servers unshuffled; the list counts the calls."""
    calls: list[int] = []

    def sample(population: Sequence[str], k: int) -> list[str]:
        calls.append(k)
        return list(population)[:k]

    monkeypatch.setattr(pages, "random", SimpleNamespace(sample=sample))
    return calls


def run(
    images: ImageClient,
    work: Path,
    exts: list[str],
    *,
    clock: FakeClock,
    cdn: list[str] = CDN,
    circumvent: bool = False,
    workers: int = 3,
    pause: Pause | None = None,
) -> list[str]:
    return download_pages(
        images,
        gallery_id=300000,
        media_id=MEDIA,
        page_exts=exts,
        work=work,
        cdn_servers=cdn,
        circumvent_load_balancer=circumvent,
        workers=workers,
        pause=pause or Pause(clock.sleep, clock),
    )


def page_url(server: str, number: int, ext: str = "jpg") -> str:
    return f"{server}/galleries/{MEDIA}/{number}.{ext}"


def served(number: int, ext: str = "jpg") -> bytes:
    return image_bytes(ext, f"/galleries/{MEDIA}/{number}.{ext}")


@pytest.mark.parametrize(
    ("ext", "good", "bad"),
    [
        ("jpg", [b"\xff\xd8\xff", MAGIC["jpg"]], [b"\xff\xd8", b"\xff\xd9\xff", MAGIC["png"]]),
        ("png", [MAGIC["png"]], [b"\x89PNG\r\n\x1a", b"\x89PNG\n\n\x1a\n", MAGIC["jpg"]]),
        ("gif", [b"GIF87a", b"GIF89a"], [b"GIF88a", b"gif89a", MAGIC["webp"]]),
        (
            "webp",
            [b"RIFF\x00\x00\x00\x00WEBP", MAGIC["webp"]],
            [b"RIFF\x00\x00\x00\x00WAVE", b"RIFF\x00\x00\x00WEBP", b"WEBP" * 3, b""],
        ),
    ],
)
def test_the_header_check_accepts_the_magic_bytes_of_its_own_type_only(
    ext: str, good: list[bytes], bad: list[bytes]
) -> None:
    check = header_ok(ext)
    assert all(check(head) for head in good)
    assert not any(check(head) for head in [*bad, b"<html>", b""])


@pytest.mark.parametrize("ext", ["jpeg", "JPG", "bmp", ""])
def test_an_unknown_extension_has_no_header_check(ext: str) -> None:
    with pytest.raises(ValueError, match="unknown image extension"):
        header_ok(ext)


def test_page_names_are_the_id_and_a_five_digit_page_number() -> None:
    assert page_name(300000, 1, "jpg") == "300000-00001.jpg"
    assert page_name(698330, 33, "webp") == "698330-00033.webp"
    assert page_name(5, 10000, "png") == "5-10000.png"


def test_every_page_comes_from_i_nhentai_net_first_and_lands_under_its_name(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path
) -> None:
    cdn = FakeCdn()
    exts = ["jpg", "png", "gif", "webp"]
    with make_images(cdn) as images:
        names = run(images, tmp_path, exts, clock=clock)
    assert names == [page_name(300000, n, ext) for n, ext in enumerate(exts, 1)]
    assert sorted(cdn.urls) == sorted(
        page_url("https://i.nhentai.net", n, ext) for n, ext in enumerate(exts, 1)
    )
    for n, ext in enumerate(exts, 1):
        assert (tmp_path / names[n - 1]).read_bytes() == served(n, ext)
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(names)


def test_circumvent_load_balancer_never_asks_i_nhentai_net(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path
) -> None:
    cdn = FakeCdn()
    cdn.script(page_url(CDN[0], 1), httpx.Response(503))
    with make_images(cdn) as images:
        run(images, tmp_path, ["jpg", "jpg"], clock=clock, circumvent=True)
    assert cdn.urls[0] in (page_url(CDN[0], 1), page_url(CDN[0], 2))
    assert page_url(CDN[1], 1) in cdn.urls
    assert not any("//i.nhentai.net/" in url for url in cdn.urls)


def test_each_page_gets_its_own_server_order(
    make_images: ImagesFactory,
    clock: FakeClock,
    tmp_path: Path,
    servers_in_given_order: list[int],
) -> None:
    with make_images(FakeCdn()) as images:
        run(images, tmp_path, ["jpg"] * 4, clock=clock)
    assert servers_in_given_order == [3, 3, 3, 3]


def test_a_good_leftover_page_is_reused_without_a_request(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path
) -> None:
    leftover = image_bytes("jpg", "from an earlier run")
    (tmp_path / "300000-00001.jpg").write_bytes(leftover)
    cdn = FakeCdn()
    with make_images(cdn) as images:
        run(images, tmp_path, ["jpg", "jpg"], clock=clock)
    assert cdn.urls == [page_url("https://i.nhentai.net", 2)]
    assert (tmp_path / "300000-00001.jpg").read_bytes() == leftover


@pytest.mark.parametrize(
    "leftover",
    [b"", b"<html>502 Bad Gateway</html>", MAGIC["png"], image_bytes("jpg", "x" * 53)],
    ids=["empty", "html", "other-type", "whole-but-one-byte-over-the-cap"],
)
def test_a_bad_leftover_page_is_deleted_and_fetched_again(
    make_images: ImagesFactory,
    clock: FakeClock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    leftover: bytes,
) -> None:
    monkeypatch.setattr(pages, "MAX_IMAGE_BYTES", 64)
    (tmp_path / "300000-00001.jpg").write_bytes(leftover)
    cdn = FakeCdn()
    with make_images(cdn) as images:
        run(images, tmp_path, ["jpg"], clock=clock)
    assert cdn.urls == [page_url("https://i.nhentai.net", 1)]
    assert (tmp_path / "300000-00001.jpg").read_bytes() == served(1)
    assert f"leftover page is incomplete, fetching it again path={tmp_path}" in caplog.text
    assert f"size={len(leftover)}" in caplog.text


def test_a_whole_leftover_of_exactly_the_cap_is_kept(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pages, "MAX_IMAGE_BYTES", 64)
    leftover = image_bytes("jpg", "x" * 52)
    assert len(leftover) == 64
    (tmp_path / "300000-00001.jpg").write_bytes(leftover)
    cdn = FakeCdn()
    with make_images(cdn) as images:
        run(images, tmp_path, ["jpg"], clock=clock)
    assert cdn.urls == []
    assert (tmp_path / "300000-00001.jpg").read_bytes() == leftover


@pytest.mark.parametrize("kind", ["directory", "symlink"])
def test_a_leftover_that_is_not_a_regular_file_is_refused(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path, kind: str
) -> None:
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(image_bytes("jpg"))
    work = tmp_path / "work"
    work.mkdir()
    page = work / "300000-00001.jpg"
    if kind == "directory":
        page.mkdir()
    else:
        page.symlink_to(outside)
    cdn = FakeCdn()
    with make_images(cdn) as images:
        with pytest.raises(FileExistsError, match="in the way and not a regular file") as caught:
            run(images, work, ["jpg"], clock=clock)
    assert caught.value.errno == errno.EEXIST
    assert cdn.urls == []
    assert page.is_dir() if kind == "directory" else page.is_symlink()
    assert outside.read_bytes() == image_bytes("jpg")


def test_a_page_gets_three_tries_waiting_as_each_server_asked(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cdn = FakeCdn()
    cdn.script(
        page_url("https://i.nhentai.net", 1), httpx.Response(503, headers={"Retry-After": "9"})
    )
    cdn.script(page_url(CDN[0], 1), httpx.Response(429))
    with make_images(cdn) as images:
        run(images, tmp_path, ["jpg"], clock=clock)
    assert cdn.urls == [page_url(s, 1) for s in ("https://i.nhentai.net", CDN[0], CDN[1])]
    assert clock.sleeps == [9.0, 5.0]
    assert (tmp_path / "300000-00001.jpg").read_bytes() == served(1)
    tries = [r for r in caplog.records if r.getMessage().startswith("page try failed")]
    assert [(r.levelno, r.getMessage()) for r in tries] == [
        (
            logging.WARNING,
            "page try failed page=300000-00001.jpg error_type=ImageError "
            f"error={page_url('https://i.nhentai.net', 1)}: HTTP 503",
        ),
        (
            logging.WARNING,
            "page try failed page=300000-00001.jpg error_type=ImageError "
            f"error={page_url(CDN[0], 1)}: HTTP 429",
        ),
    ]


def test_a_page_failing_three_tries_fails_with_the_last_error_and_no_fourth_try(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path
) -> None:
    cdn = FakeCdn()
    cdn.broken[f"/galleries/{MEDIA}/1.jpg"] = 500
    with make_images(cdn) as images:
        with pytest.raises(LibraryError, match="1 of 1 pages missing") as caught:
            run(images, tmp_path, ["jpg"], clock=clock)
    assert "failed 3 tries, last: https://i2.nhentai.net/galleries" in str(caught.value)
    assert cdn.urls == [page_url(s, 1) for s in ("https://i.nhentai.net", CDN[0], CDN[1])]
    assert clock.sleeps == [5.0, 5.0]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("cdn_servers", "circumvent", "order"),
    [
        (CDN[:1], True, [CDN[0]] * 3),
        (CDN[:2], True, [CDN[0], CDN[1], CDN[0]]),
        (CDN[:1], False, ["https://i.nhentai.net", CDN[0], "https://i.nhentai.net"]),
    ],
)
def test_the_server_order_cycles_when_there_are_fewer_than_three(
    make_images: ImagesFactory,
    clock: FakeClock,
    tmp_path: Path,
    cdn_servers: list[str],
    circumvent: bool,
    order: list[str],
) -> None:
    cdn = FakeCdn()
    cdn.broken[f"/galleries/{MEDIA}/1.jpg"] = 302
    with make_images(cdn) as images:
        with pytest.raises(LibraryError):
            run(images, tmp_path, ["jpg"], clock=clock, cdn=cdn_servers, circumvent=circumvent)
    assert cdn.urls == [page_url(server, 1) for server in order]
    # A redirect carries no Retry-After, so the next server is tried at once.
    assert clock.sleeps == []


def test_a_404_stops_that_page_at_once_and_blames_stale_page_data(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path
) -> None:
    cdn = FakeCdn()
    cdn.broken[f"/galleries/{MEDIA}/2.jpg"] = 404
    with make_images(cdn) as images:
        with pytest.raises(LibraryError, match="1 of 3 pages missing") as caught:
            run(images, tmp_path, ["jpg", "jpg", "jpg"], clock=clock)
    assert "300000-00002.jpg is not on the image servers (HTTP 404)" in str(caught.value)
    assert "page data in the database may be stale" in str(caught.value)
    assert sum(url.endswith("/2.jpg") for url in cdn.urls) == 1
    assert clock.sleeps == []
    # The good pages stay for the next run; nothing half-written does.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["300000-00001.jpg", "300000-00003.jpg"]


def test_every_missing_page_is_logged_and_counted_after_all_pages_had_their_tries(
    make_images: ImagesFactory,
    clock: FakeClock,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cdn = FakeCdn()
    for number in (1, 3):
        cdn.broken[f"/galleries/{MEDIA}/{number}.jpg"] = 404
    with make_images(cdn) as images:
        with pytest.raises(LibraryError, match="gallery 300000: 2 of 4 pages missing"):
            run(images, tmp_path, ["jpg"] * 4, clock=clock, workers=1)
    failed = [r for r in caplog.records if r.getMessage().startswith("page failed")]
    assert [r.levelno for r in failed] == [logging.ERROR, logging.ERROR]
    assert all("id=300000 error_type=LibraryError" in r.getMessage() for r in failed)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["300000-00002.jpg", "300000-00004.jpg"]


@pytest.mark.parametrize("workers", [1, 3, 16])
def test_the_worker_count_does_not_change_the_result(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path, workers: int
) -> None:
    exts = ["jpg", "png", "webp", "gif"] * 5
    with make_images(FakeCdn(), workers=workers) as images:
        names = run(images, tmp_path, exts, clock=clock, workers=workers)
    assert names == [page_name(300000, n, ext) for n, ext in enumerate(exts, 1)]
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == {
        names[n - 1]: served(n, ext) for n, ext in enumerate(exts, 1)
    }


@pytest.mark.parametrize(("workers", "parallel"), [(2, True), (1, False)])
def test_workers_download_pages_at_the_same_time(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path, workers: int, parallel: bool
) -> None:
    # Each answer waits for a second request to be in flight: only parallel workers get past.
    barrier = threading.Barrier(2, timeout=0.5)
    cdn = FakeCdn()

    def handler(request: httpx.Request) -> Any:
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            raise httpx.ConnectTimeout("no second request in flight") from None
        return cdn(request)

    with make_images(handler, workers=workers) as images:
        if parallel:
            run(images, tmp_path, ["jpg", "jpg"], clock=clock, workers=workers)
        else:
            with pytest.raises(LibraryError):
                run(images, tmp_path, ["jpg", "jpg"], clock=clock, workers=workers)
    assert len(cdn.requests) == (2 if parallel else 0)


def test_a_server_answer_shaped_like_an_image_but_wrong_counts_as_a_failed_try(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path
) -> None:
    cdn = FakeCdn()
    cdn.script(page_url("https://i.nhentai.net", 1), image_response(b"<html>oops</html>"))
    with make_images(cdn) as images:
        run(images, tmp_path, ["jpg"], clock=clock)
    assert cdn.urls == [page_url("https://i.nhentai.net", 1), page_url(CDN[0], 1)]
    assert (tmp_path / "300000-00001.jpg").read_bytes() == served(1)


def test_an_unusable_url_counts_as_a_failed_try_and_the_next_server_is_asked(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path
) -> None:
    cdn = FakeCdn()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "i.nhentai.net":
            cdn.requests.append(request)
            raise httpx.InvalidURL("Invalid non-printable ASCII character in URL")
        return cdn(request)

    with make_images(handler) as images:
        run(images, tmp_path, ["jpg"], clock=clock)
    assert cdn.urls == [page_url("https://i.nhentai.net", 1), page_url(CDN[0], 1)]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["300000-00001.jpg"]
    assert clock.sleeps == []


class StillClock:
    """A clock that never moves; sleeps are only recorded, from any thread."""

    def __init__(self) -> None:
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return 1000.0

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        if len(self.sleeps) > 10:
            raise AssertionError("a wait that never ends")


def test_a_pause_waits_until_its_time_and_logs_only_when_a_new_one_starts(
    clock: FakeClock, caplog: pytest.LogCaptureFixture
) -> None:
    pause = Pause(clock.sleep, clock)
    pause.wait()
    assert clock.sleeps == []
    pause.extend(20, "a.jpg")
    pause.extend(5, "b.jpg")
    pause.wait()
    assert clock.sleeps == [20.0]
    pause.wait()
    assert clock.sleeps == [20.0]
    pause.extend(7, "c.jpg")
    pause.wait()
    assert clock.sleeps == [20.0, 7.0]
    assert [r.getMessage() for r in caplog.records] == [
        "image servers asked to slow down, all page downloads wait wait=20s page=a.jpg",
        "image servers asked to slow down, all page downloads wait wait=7s page=c.jpg",
    ]


def test_one_429_makes_the_other_workers_wait_and_three_tries_still_hold(
    make_images: ImagesFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    still = StillClock()
    first_tries = threading.Barrier(2, timeout=5)
    both_paused = threading.Barrier(2, timeout=5)
    seen: list[str] = []
    real_extend = Pause.extend

    def extend(self: Pause, seconds: float, page: str) -> None:
        real_extend(self, seconds, page)
        if len(seen) <= 2:
            both_paused.wait()

    monkeypatch.setattr(Pause, "extend", extend)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if len(seen) <= 2:
            first_tries.wait()
        return httpx.Response(429, headers={"Retry-After": "20"})

    with make_images(handler, workers=2) as images:
        with pytest.raises(LibraryError, match="2 of 2 pages missing"):
            download_pages(
                images,
                gallery_id=300000,
                media_id=MEDIA,
                page_exts=["jpg", "jpg"],
                work=tmp_path,
                cdn_servers=CDN,
                circumvent_load_balancer=False,
                workers=2,
                pause=Pause(still.sleep, still),
            )
    assert sorted(url.rsplit("/", 1)[1] for url in seen) == ["1.jpg"] * 3 + ["2.jpg"] * 3
    # Both pages waited the shared 20 s before each later try, not only the page that got it.
    assert still.sleeps == [20.0] * 4
    pauses = [r for r in caplog.records if "asked to slow down" in r.getMessage()]
    assert len(pauses) == 1
    assert "wait=20s" in pauses[0].getMessage()


def test_one_pause_carries_its_wait_into_the_next_gallery(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path
) -> None:
    cdn = FakeCdn()
    for server in ("https://i.nhentai.net", *CDN[:2]):
        cdn.script(page_url(server, 1), httpx.Response(503, headers={"Retry-After": "30"}))
    for gallery in ("a", "b"):
        (tmp_path / gallery).mkdir()
    pause = Pause(clock.sleep, clock)
    with make_images(cdn) as images:
        with pytest.raises(LibraryError):
            run(images, tmp_path / "a", ["jpg"], clock=clock, pause=pause)
        assert clock.sleeps == [30.0, 30.0]
        run(images, tmp_path / "b", ["jpg"], clock=clock, pause=pause)
    assert clock.sleeps == [30.0, 30.0, 30.0]


def test_a_disk_error_in_a_worker_fails_the_gallery_with_the_os_error_as_cause(
    make_images: ImagesFactory,
    clock: FakeClock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def disk_full(source: object, target: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("app.services.nhentai.client.os.replace", disk_full)
    with make_images(FakeCdn()) as images:
        with pytest.raises(LibraryError, match="1 of 1 pages missing") as caught:
            run(images, tmp_path, ["jpg"], clock=clock)
    assert isinstance(caught.value.__cause__, OSError)
    assert caught.value.__cause__.errno == errno.ENOSPC
    assert list(tmp_path.iterdir()) == []


def test_a_server_that_fails_the_host_rule_is_a_wiring_error_not_a_missing_page(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path
) -> None:
    cdn = FakeCdn()
    with make_images(cdn) as images:
        with pytest.raises(ValueError, match="not an image server URL"):
            run(
                images,
                tmp_path,
                ["jpg"],
                clock=clock,
                cdn=["http://i1.nhentai.net"],
                circumvent=True,
            )
    assert cdn.requests == []


def test_a_programming_error_in_a_worker_comes_out_unchanged(
    clock: FakeClock, tmp_path: Path
) -> None:
    class Broken:
        def download(self, *args: object) -> int:
            raise TypeError("wrong arguments")

    with pytest.raises(TypeError, match="wrong arguments"):
        run(Broken(), tmp_path, ["jpg"], clock=clock)  # type: ignore[arg-type]


def test_ctrl_c_drops_the_queued_pages_and_lets_the_running_one_finish(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path
) -> None:
    started = threading.Event()
    cdn = FakeCdn()

    def slow(request: httpx.Request) -> httpx.Response:
        started.set()
        time.sleep(0.4)
        return cdn(request)

    def interrupt() -> None:
        started.wait(5)
        # Let the main thread finish queueing and block in its wait before Ctrl+C lands.
        time.sleep(0.1)
        os.kill(os.getpid(), signal.SIGINT)

    threading.Thread(target=interrupt, daemon=True).start()
    with make_images(slow, workers=1) as images:
        with pytest.raises(KeyboardInterrupt):
            run(images, tmp_path, ["jpg"] * 10, clock=clock, workers=1)
    assert len(cdn.requests) == 1
    assert [p.name for p in tmp_path.iterdir()] == ["300000-00001.jpg"]


def whole(ext: str) -> bytes:
    return image_bytes(ext, "from an earlier run")


def webp_size_off_by(delta: int) -> bytes:
    good = whole("webp")
    size = int.from_bytes(good[4:8], "little") + delta
    return good[:4] + size.to_bytes(4, "little") + good[8:]


@pytest.mark.parametrize(
    ("ext", "leftover"),
    [
        ("jpg", whole("jpg")[:-1]),
        ("jpg", whole("jpg") + b"\x00"),
        ("png", whole("png")[:-1]),
        ("png", whole("png")[:-4] + b"\x00\x00\x00\x00"),
        ("gif", whole("gif")[:-1]),
        ("webp", webp_size_off_by(1)),
        ("webp", webp_size_off_by(-1)),
        ("webp", whole("webp") + b"\x00"),
        ("jpg", MAGIC["jpg"][:4]),
        ("gif", b"GIF89a"),
    ],
    ids=[
        "jpg-cut-by-one",
        "jpg-trailing-byte",
        "png-iend-cut",
        "png-wrong-crc",
        "gif-no-trailer",
        "webp-size-one-over",
        "webp-size-one-under",
        "webp-trailing-byte",
        "jpg-shorter-than-12",
        "gif-shorter-than-12",
    ],
)
def test_a_leftover_page_that_does_not_end_as_its_format_must_is_fetched_again(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path, ext: str, leftover: bytes
) -> None:
    assert header_ok(ext)(leftover[:12])
    (tmp_path / f"300000-00001.{ext}").write_bytes(leftover)
    cdn = FakeCdn()
    with make_images(cdn) as images:
        run(images, tmp_path, [ext], clock=clock)
    assert cdn.urls == [page_url("https://i.nhentai.net", 1, ext)]
    assert (tmp_path / f"300000-00001.{ext}").read_bytes() == served(1, ext)


@pytest.mark.parametrize("ext", ["jpg", "png", "gif", "webp"])
def test_a_leftover_page_that_ends_as_its_format_must_is_kept(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path, ext: str
) -> None:
    (tmp_path / f"300000-00001.{ext}").write_bytes(whole(ext))
    cdn = FakeCdn()
    with make_images(cdn) as images:
        run(images, tmp_path, [ext], clock=clock)
    assert cdn.urls == []
    assert (tmp_path / f"300000-00001.{ext}").read_bytes() == whole(ext)


def test_a_wait_sleeps_again_when_the_pause_moves_later_during_the_sleep(clock: FakeClock) -> None:
    def sleep(seconds: float) -> None:
        clock.sleep(seconds)
        if len(clock.sleeps) == 1:
            pause.extend(5, "late.jpg")

    pause = Pause(sleep, clock)
    pause.extend(10, "first.jpg")
    pause.wait()
    assert clock.sleeps == [10.0, 5.0]


def test_a_wait_does_not_sleep_again_for_an_extend_that_ends_sooner(clock: FakeClock) -> None:
    def sleep(seconds: float) -> None:
        pause.extend(3, "short.jpg")
        clock.sleep(seconds)

    pause = Pause(sleep, clock)
    pause.extend(10, "first.jpg")
    pause.wait()
    assert clock.sleeps == [10.0]


def test_a_wait_picks_up_an_extend_from_another_worker(clock: FakeClock) -> None:
    sleeping, extended = threading.Event(), threading.Event()

    def sleep(seconds: float) -> None:
        sleeping.set()
        assert extended.wait(5)
        clock.sleep(seconds)

    pause = Pause(sleep, clock)

    def other_worker() -> None:
        assert sleeping.wait(5)
        pause.extend(30, "other.jpg")
        extended.set()

    worker = threading.Thread(target=other_worker)
    worker.start()
    pause.extend(10, "first.jpg")
    pause.wait()
    worker.join(5)
    assert clock.sleeps == [10.0, 20.0]


def test_a_clock_that_does_not_move_still_sleeps_once() -> None:
    still = StillClock()
    pause = Pause(still.sleep, still)
    pause.extend(20, "a.jpg")
    pause.wait()
    assert still.sleeps == [20.0]


@pytest.mark.parametrize("status", [429, 503])
def test_retry_after_0_means_try_the_next_server_at_once_without_a_pause(
    make_images: ImagesFactory,
    clock: FakeClock,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    cdn = FakeCdn()
    cdn.script(
        page_url("https://i.nhentai.net", 1), httpx.Response(status, headers={"Retry-After": "0"})
    )
    with make_images(cdn) as images:
        run(images, tmp_path, ["jpg"], clock=clock)
    assert cdn.urls == [page_url("https://i.nhentai.net", 1), page_url(CDN[0], 1)]
    assert clock.sleeps == []
    assert "asked to slow down" not in caplog.text
    assert "page try failed" in caplog.text


def test_the_last_error_of_a_page_is_the_cause_of_its_failure(
    make_images: ImagesFactory, clock: FakeClock, tmp_path: Path
) -> None:
    cdn = FakeCdn()
    cdn.broken[f"/galleries/{MEDIA}/1.jpg"] = 500
    with make_images(cdn) as images:
        with pytest.raises(LibraryError, match="failed 3 tries") as caught:
            pages._fetch_page(
                images,
                ["https://i.nhentai.net", *CDN[:2]],
                f"/galleries/{MEDIA}/1.jpg",
                tmp_path / "300000-00001.jpg",
                "jpg",
                Pause(clock.sleep, clock),
            )
    cause = caught.value.__cause__
    assert isinstance(cause, ImageError)
    assert str(cause) == f"{page_url(CDN[1], 1)}: HTTP 500"
