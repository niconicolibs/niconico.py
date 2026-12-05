"""Security regression tests for video download handling."""

from __future__ import annotations

import asyncio
import concurrent.futures
import errno
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Self

import pytest
import requests

import niconico.video.watch as watch_module
from niconico import NicoNico
from niconico.exceptions import DownloadError
from niconico.video.watch import (
    _cookie_value_for_url,
    _format_output_path,
    _has_hostname_verifying_tls_backend,
    _install_download,
    _install_download_async,
    _is_link_or_reparse_point,
    _secure_ffmpeg_executable,
    _storyboard_image_url,
    _terminate_process,
    _terminate_process_async,
    _validate_ffmpeg_timeout,
)

if TYPE_CHECKING:
    from os import stat_result


def test_format_output_path_keeps_template_directories_but_sanitizes_metadata() -> None:
    """Remote titles and owners cannot add path components."""
    watch_data = SimpleNamespace(
        video=SimpleNamespace(id_="sm9", title="/../../outside"),
        owner=SimpleNamespace(id_=1, nickname="owner\\name"),
    )

    output = _format_output_path(
        "downloads/%(title)s/%(owner)s.%(ext)s",
        watch_data,
        extension="mp4",
    )

    assert output == "downloads/_.._.._outside/owner_name.mp4"


@pytest.mark.parametrize(
    ("title", "template"),
    [
        ("..x", "downloads/%(title).2s/video.%(ext)s"),
        ("CONcert", "downloads/%(title).3s/video.%(ext)s"),
        ("title", "downloads/%(title)10s/video.%(ext)s"),
        ("title", "downloads/%(title)r/video.%(ext)s"),
    ],
)
def test_format_output_path_rejects_transforming_conversion_specs(
    title: str,
    template: str,
) -> None:
    """Formatting cannot recreate traversal or device names from safe metadata."""
    watch_data = SimpleNamespace(
        video=SimpleNamespace(id_="sm9", title=title),
        owner=SimpleNamespace(id_=1, nickname="owner"),
    )

    with pytest.raises(DownloadError, match="plain"):
        _format_output_path(template, watch_data, extension="mp4")


def test_storyboard_image_url_never_replaces_the_trusted_authority() -> None:
    """A metadata image name is encoded strictly as a URL path component."""
    image_url = _storyboard_image_url(
        "https://delivery.domand.nicovideo.jp?token=1",
        "evil.example/../image",
    )

    assert image_url == (
        "https://delivery.domand.nicovideo.jp/evil.example%2F..%2Fimage?token=1"
    )


def test_windows_reparse_points_are_treated_as_link_redirection() -> None:
    """Windows junctions and other reparse points are rejected like symlinks."""
    reparse_attribute = 0x400
    mount_point_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
    cloud_placeholder_tag = 0x9000001A
    linux_name_surrogate_tag = 0xA000001D
    legacy_reparse_point = SimpleNamespace(
        lstat=lambda: SimpleNamespace(
            st_mode=stat.S_IFDIR,
            st_file_attributes=reparse_attribute,
        ),
    )
    junction = SimpleNamespace(
        lstat=lambda: SimpleNamespace(
            st_mode=stat.S_IFDIR,
            st_file_attributes=reparse_attribute,
            st_reparse_tag=mount_point_tag,
        ),
    )
    cloud_placeholder = SimpleNamespace(
        lstat=lambda: SimpleNamespace(
            st_mode=stat.S_IFREG,
            st_file_attributes=reparse_attribute,
            st_reparse_tag=cloud_placeholder_tag,
        ),
    )
    name_surrogate = SimpleNamespace(
        lstat=lambda: SimpleNamespace(
            st_mode=stat.S_IFDIR,
            st_file_attributes=reparse_attribute,
            st_reparse_tag=linux_name_surrogate_tag,
        ),
    )

    assert _is_link_or_reparse_point(legacy_reparse_point)  # type: ignore[arg-type]
    assert _is_link_or_reparse_point(junction)  # type: ignore[arg-type]
    assert _is_link_or_reparse_point(name_surrogate)  # type: ignore[arg-type]
    assert not _is_link_or_reparse_point(cloud_placeholder)  # type: ignore[arg-type]


def test_install_download_refuses_a_dangling_destination_symlink(tmp_path: Path) -> None:
    """Final output installation never follows or replaces a planted link."""
    temporary = tmp_path / "temporary.mp4"
    destination = tmp_path / "video.mp4"
    temporary.write_bytes(b"video")
    try:
        destination.symlink_to(tmp_path / "attacker-target")
    except OSError as e:
        pytest.skip(f"symlink creation is unavailable: {e}")

    with pytest.raises(DownloadError, match="already exists"):
        _install_download(temporary, destination)

    assert destination.is_symlink()
    assert temporary.read_bytes() == b"video"


def test_install_download_uses_exclusive_copy_when_hard_links_are_unsupported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Filesystems without hard links retain no-overwrite installation semantics."""
    temporary = tmp_path / "temporary.mp4"
    destination = tmp_path / "video.mp4"
    temporary.write_bytes(b"video")

    def unsupported_link(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOTSUP, "hard links unsupported")

    monkeypatch.setattr(watch_module.os, "link", unsupported_link)
    _install_download(temporary, destination)
    assert destination.read_bytes() == b"video"

    with pytest.raises(DownloadError, match="already exists"):
        _install_download(temporary, destination)
    assert destination.read_bytes() == b"video"


def test_async_install_rolls_back_before_propagating_cancellation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancelled commit removes its output before reporting cancellation."""
    temporary = tmp_path / "temporary.mp4"
    destination = tmp_path / "video.mp4"
    temporary.write_bytes(b"video")
    started = threading.Event()
    release = threading.Event()

    def delayed_install(source: Path, target: Path) -> tuple[int, int]:
        started.set()
        assert release.wait(timeout=5)
        target.write_bytes(source.read_bytes())
        target_stat = target.stat()
        return target_stat.st_dev, target_stat.st_ino

    monkeypatch.setattr(watch_module, "_install_download", delayed_install)

    async def cancel_install() -> None:
        task = asyncio.create_task(_install_download_async(temporary, destination))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_install())
    assert not destination.exists()


def test_async_install_rolls_back_when_identity_lookup_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A metadata error after a cancelled hard-link commit cannot leak output."""
    temporary = tmp_path / "temporary.mp4"
    destination = tmp_path / "video.mp4"
    temporary.write_bytes(b"video")
    started = threading.Event()
    release = threading.Event()
    original_link = watch_module.os.link
    original_lstat = Path.lstat

    def delayed_link(source: Path, target: Path, *, follow_symlinks: bool) -> None:
        original_link(source, target, follow_symlinks=follow_symlinks)
        started.set()
        assert release.wait(timeout=5)

    def fail_destination_lstat(path: Path) -> stat_result:
        if path == destination:
            raise OSError(errno.EIO, "metadata unavailable")
        return original_lstat(path)

    monkeypatch.setattr(watch_module.os, "link", delayed_link)
    monkeypatch.setattr(Path, "lstat", fail_destination_lstat)

    async def cancel_install() -> None:
        task = asyncio.create_task(_install_download_async(temporary, destination))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_install())
    assert not destination.exists()


def test_async_install_rolls_back_when_staging_cleanup_is_cancelled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancellation during post-commit cleanup cannot leave a successful output."""
    temporary = tmp_path / "temporary.mp4"
    destination = tmp_path / "video.mp4"
    temporary.write_bytes(b"video")
    started = threading.Event()
    release = threading.Event()

    def delayed_cleanup(_temporary: Path) -> None:
        started.set()
        assert release.wait(timeout=5)

    monkeypatch.setattr(watch_module, "_cleanup_temporary_download", delayed_cleanup)

    async def cancel_cleanup() -> None:
        task = asyncio.create_task(_install_download_async(temporary, destination))
        assert await asyncio.to_thread(started.wait, 5)
        assert destination.exists()
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_cleanup())
    assert not destination.exists()


def test_async_install_preserves_cancellation_when_worker_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A worker failure is retained as the cause of pending cancellation."""
    temporary = tmp_path / "temporary.mp4"
    destination = tmp_path / "video.mp4"
    temporary.write_bytes(b"video")
    started = threading.Event()
    release = threading.Event()

    def delayed_failure(_source: Path, _target: Path) -> tuple[int, int]:
        started.set()
        assert release.wait(timeout=5)
        raise DownloadError(message="install failed")

    monkeypatch.setattr(watch_module, "_install_download", delayed_failure)

    async def cancel_install() -> None:
        task = asyncio.create_task(_install_download_async(temporary, destination))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError) as error:
            await task
        assert isinstance(error.value.__cause__, DownloadError)

    asyncio.run(cancel_install())
    assert not destination.exists()


def test_ffmpeg_process_cleanup_terminates_sync_and_async_children() -> None:
    """Cancellation helpers do not leave FFmpeg-like child processes running."""
    command = [sys.executable, "-c", "import time; time.sleep(60)"]
    process = subprocess.Popen(command)  # noqa: S603
    _terminate_process(process)
    assert process.poll() is not None

    async def terminate_async_child() -> None:
        async_process = await asyncio.create_subprocess_exec(*command)
        await _terminate_process_async(async_process)
        assert async_process.returncode is not None

    asyncio.run(terminate_async_child())


def test_downloads_terminate_ffmpeg_for_unexpected_control_flow(  # noqa: C901
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Signal-like BaseExceptions cannot strand synchronous or asynchronous FFmpeg."""

    class InjectedControlFlow(BaseException):
        """Stand in for SystemExit or an exception raised by a signal handler."""

    client = NicoNico()
    watch_client = client.video.watch
    watch_data = SimpleNamespace(video=SimpleNamespace(id_="sm9", title="video"), owner=None)
    monkeypatch.setattr(
        watch_client,
        "get_outputs",
        lambda _watch_data, **_kwargs: {"default": ["video", "audio"]},
    )
    monkeypatch.setattr(
        watch_client,
        "_get_hls_download_data",
        lambda _watch_data, _outputs: (
            "https://delivery.domand.nicovideo.jp/hls/video.m3u8",
            None,
        ),
    )
    ffmpeg_executable = "/usr/bin/ffmpeg"
    monkeypatch.setattr(watch_module, "_secure_ffmpeg_executable", lambda: ffmpeg_executable)

    class FakeSyncProcess:
        def __init__(self) -> None:
            self.returncode: int | None = None
            self.wait_calls = 0
            self.terminated = False

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def poll(self) -> int | None:
            return self.returncode

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.returncode = -9

        def wait(self, *, timeout: float | None = None) -> int:
            del timeout
            self.wait_calls += 1
            if self.wait_calls == 1:
                raise InjectedControlFlow
            self.returncode = -15
            return self.returncode

    sync_process = FakeSyncProcess()
    sync_launch: dict[str, object] = {}

    def create_sync_process(*_args: object, **kwargs: object) -> FakeSyncProcess:
        sync_launch.update(kwargs)
        return sync_process

    monkeypatch.setattr(watch_module.subprocess, "Popen", create_sync_process)
    with pytest.raises(InjectedControlFlow):
        watch_client.download_video(
            watch_data,
            "default",
            str(tmp_path / "sync.mp4"),
        )
    assert sync_process.terminated
    assert sync_launch["cwd"] == str(Path(ffmpeg_executable).parent)

    class FakeAsyncProcess:
        def __init__(self) -> None:
            self.returncode: int | None = None
            self.wait_calls = 0
            self.terminated = False

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            self.wait_calls += 1
            if self.wait_calls == 1:
                raise InjectedControlFlow
            self.returncode = -15
            return self.returncode

    async_process = FakeAsyncProcess()
    async_launch: dict[str, object] = {}

    async def create_process(*_args: object, **kwargs: object) -> FakeAsyncProcess:
        async_launch.update(kwargs)
        return async_process

    monkeypatch.setattr(watch_module.asyncio, "create_subprocess_exec", create_process)
    with pytest.raises(InjectedControlFlow):
        asyncio.run(
            watch_client.download_video_async(
                watch_data,
                "default",
                str(tmp_path / "async.mp4"),
            ),
        )
    assert async_process.terminated
    assert async_launch["cwd"] == str(Path(ffmpeg_executable).parent)


def test_async_process_cleanup_survives_repeated_cancellation() -> None:
    """A second cancellation cannot interrupt child termination and reaping."""

    class DelayedProcess:
        returncode: int | None = None

        def terminate(self) -> None:
            return

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            await asyncio.sleep(0.02)
            self.returncode = -15
            return self.returncode

    async def cancel_cleanup() -> None:
        process = DelayedProcess()
        task = asyncio.create_task(_terminate_process_async(process))  # type: ignore[arg-type]
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert process.returncode is not None

    asyncio.run(cancel_cleanup())


@pytest.mark.parametrize("timeout", [True, 0, -1, float("nan"), float("inf"), "10"])
def test_ffmpeg_timeout_rejects_invalid_deadlines(timeout: object) -> None:
    """Sync and async downloads share strict finite-positive timeout validation."""
    with pytest.raises(ValueError, match="finite positive"):
        _validate_ffmpeg_timeout(timeout)  # type: ignore[arg-type]


def test_ffmpeg_timeout_accepts_none_and_positive_numbers() -> None:
    """Valid deadline values retain their normalized meaning."""
    positive_integer = 2
    positive_fraction = 0.5
    assert _validate_ffmpeg_timeout(None) is None
    assert _validate_ffmpeg_timeout(positive_integer) == float(positive_integer)
    assert _validate_ffmpeg_timeout(positive_fraction) == positive_fraction


def test_ffmpeg_version_gate_rejects_pre_hostname_verification_releases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Downloads require FFmpeg 8+ or a hostname-validating TLS backend."""
    executable = tmp_path / "ffmpeg"
    executable.write_bytes(b"")
    monkeypatch.setattr(watch_module.sys, "platform", "linux")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(watch_module.shutil, "which", lambda _name: "./ffmpeg")
    for key in (
        "FFREPORT",
        "NICONICO_USER_SESSION",
        "NICONICO_TEST_EMAIL",
        "NICONICO_TEST_PASSWORD",
    ):
        monkeypatch.setenv(key, "secret")
    run_kwargs: dict[str, object] = {}

    def ffmpeg_version_8(*_args: object, **kwargs: object) -> SimpleNamespace:
        run_kwargs.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="ffmpeg version 8.0.1 Copyright")

    monkeypatch.setattr(watch_module.subprocess, "run", ffmpeg_version_8)
    assert _secure_ffmpeg_executable() == str(executable.resolve())
    assert run_kwargs["stdin"] is subprocess.DEVNULL
    child_environment = run_kwargs["env"]
    assert isinstance(child_environment, dict)
    assert not set(child_environment) & {
        "FFREPORT",
        "NICONICO_USER_SESSION",
        "NICONICO_TEST_EMAIL",
        "NICONICO_TEST_PASSWORD",
    }

    monkeypatch.setattr(
        watch_module.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout="ffmpeg version 7.1.2 Copyright",
        ),
    )
    with pytest.raises(DownloadError, match="FFmpeg 8 or newer"):
        _secure_ffmpeg_executable()

    monkeypatch.setattr(
        watch_module.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout="ffmpeg version N-118000 configuration: --enable-openssl",
        ),
    )
    with pytest.raises(DownloadError, match="FFmpeg 8 or newer"):
        _secure_ffmpeg_executable()

    for backend in (
        "--enable-gnutls",
        "--enable-libtls",
    ):
        monkeypatch.setattr(
            watch_module.subprocess,
            "run",
            lambda *_args, backend=backend, **_kwargs: SimpleNamespace(
                returncode=0,
                stdout=f"ffmpeg version N-118000 configuration: {backend}",
            ),
        )
        assert _secure_ffmpeg_executable() == str(executable.resolve())


@pytest.mark.parametrize("suffix", [".bat", ".cmd"])
def test_windows_ffmpeg_resolver_rejects_script_launchers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
) -> None:
    """Remote output names can never reach an implicitly shelled batch launcher."""
    launcher = tmp_path / f"ffmpeg{suffix}"
    launcher.write_text("@echo off\n", encoding="utf-8")
    monkeypatch.setattr(watch_module.sys, "platform", "win32")
    monkeypatch.setenv("PATH", str(tmp_path))

    def unexpected_probe(*_args: object, **_kwargs: object) -> None:
        pytest.fail("A script launcher must be rejected before the version probe")

    monkeypatch.setattr(watch_module.subprocess, "run", unexpected_probe)

    with pytest.raises(DownloadError, match="secure FFmpeg installation"):
        _secure_ffmpeg_executable()


def test_windows_ffmpeg_resolver_ignores_current_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows must not implicitly execute an FFmpeg planted in the working directory."""
    planted = tmp_path / "ffmpeg.exe"
    planted.write_bytes(b"planted")
    safe_directory = tmp_path / "safe-bin"
    safe_directory.mkdir()
    safe = safe_directory / "ffmpeg.exe"
    safe.write_bytes(b"safe")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(safe_directory))
    monkeypatch.setattr(watch_module.sys, "platform", "win32")
    probed: list[str] = []
    probe_kwargs: dict[str, object] = {}

    def safe_probe(command: list[str], **kwargs: object) -> SimpleNamespace:
        probed.append(command[0])
        probe_kwargs.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="ffmpeg version 8.0 Copyright")

    monkeypatch.setattr(watch_module.subprocess, "run", safe_probe)

    assert _secure_ffmpeg_executable() == str(safe.resolve())
    assert probed == [str(safe.resolve())]
    assert probe_kwargs["cwd"] == str(safe_directory.resolve())


@pytest.mark.parametrize(
    ("platform", "configuration", "expected"),
    [
        ("darwin", "", True),
        ("darwin", "--disable-securetransport", False),
        ("darwin", "--enable-openssl", False),
        ("darwin", "--enable-mbedtls", False),
        ("win32", "", True),
        ("win32", "--disable-schannel", False),
        ("win32", "--enable-openssl", False),
        ("win32", "--enable-mbedtls", False),
        ("linux", "", False),
        ("linux", "--enable-gnutls", True),
        ("linux", "--enable-gnutls --enable-openssl", False),
        ("linux", "--enable-libtls --enable-mbedtls", False),
        ("linux", "--enable-gnutls --disable-gnutls", False),
        ("linux", "--enable-gnutls-in-name-only", False),
        ("linux", "--enable-mbedtls", False),
    ],
)
def test_pre_ffmpeg_8_tls_backend_detection(
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    configuration: str,
    expected: object,
) -> None:
    """Native TLS is autodetected only on its platform without an explicitly unsafe backend."""
    monkeypatch.setattr(watch_module.sys, "platform", platform)

    assert _has_hostname_verifying_tls_backend(configuration) is expected


def test_invalid_ffmpeg_command_cleans_private_staging_directories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Command validation failures clean both sync and async staging directories."""
    client = NicoNico()
    monkeypatch.setattr(watch_module, "_secure_ffmpeg_executable", lambda: "/usr/bin/ffmpeg")
    watch_client = client.video.watch
    temporary_suffixes: list[str] = []
    original_temporary_path = watch_module._temporary_download_path  # noqa: SLF001

    def capture_temporary_path(destination: Path, suffix: str) -> Path:
        temporary_suffixes.append(suffix)
        return original_temporary_path(destination, suffix)

    monkeypatch.setattr(watch_module, "_temporary_download_path", capture_temporary_path)
    watch_data = SimpleNamespace(
        video=SimpleNamespace(id_="sm9", title="video"),
        owner=None,
    )

    def get_outputs(_watch_data: object, *, audio_only: bool = False) -> dict[str, list[str]]:
        assert audio_only is False
        return {"default": ["video", "audio"]}

    monkeypatch.setattr(watch_client, "get_outputs", get_outputs)
    monkeypatch.setattr(
        watch_client,
        "get_hls_content_url",
        lambda _watch_data, _outputs: "https://delivery.domand.nicovideo.jp/video.m3u8",
    )
    client.session.cookies.set("domand_bid", "invalid;cookie", domain=".nicovideo.jp")

    with pytest.raises(DownloadError, match="invalid download cookie"):
        watch_client.download_video(
            watch_data,
            "default",
            str(tmp_path / "sync.mkv"),
        )
    assert list(tmp_path.glob(".niconico-*")) == []

    with pytest.raises(DownloadError, match="invalid download cookie"):
        asyncio.run(
            watch_client.download_video_async(
                watch_data,
                "default",
                str(tmp_path / "async.webm"),
            ),
        )
    assert list(tmp_path.glob(".niconico-*")) == []
    assert temporary_suffixes == [".mkv", ".webm"]


def test_hls_cookie_selection_uses_domain_path_and_secure_policy() -> None:
    """Only the cookie Requests would send to the returned HLS URL is forwarded."""
    cookies = requests.cookies.RequestsCookieJar()
    cookies.set(
        "domand_bid",
        "matching",
        domain="delivery.domand.nicovideo.jp",
        path="/hls",
        secure=True,
    )
    cookies.set("domand_bid", "wrong-domain", domain="example.com", path="/")
    cookies.set("domand_bid", "wrong-path", domain=".nicovideo.jp", path="/other")

    assert (
        _cookie_value_for_url(
            cookies,
            "domand_bid",
            "https://delivery.domand.nicovideo.jp/hls/video.m3u8",
        )
        == "matching"
    )


def test_hls_cookie_selection_rejects_ambiguous_applicable_cookies() -> None:
    """Duplicate applicable capabilities cannot be chosen by jar iteration order."""
    cookies = requests.cookies.RequestsCookieJar()
    cookies.set("domand_bid", "broad", domain=".nicovideo.jp", path="/")
    cookies.set(
        "domand_bid",
        "narrow",
        domain="delivery.domand.nicovideo.jp",
        path="/hls",
    )

    with pytest.raises(DownloadError, match="Multiple download cookies"):
        _cookie_value_for_url(
            cookies,
            "domand_bid",
            "https://delivery.domand.nicovideo.jp/hls/video.m3u8",
        )


def test_hls_url_and_download_cookie_are_captured_atomically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent downloads cannot pair one response URL with another cookie."""
    client = NicoNico()
    watch_clients = (client.video.watch, type(client.video.watch)(client))

    def fake_hls_request(_watch_data: object, outputs: list[list[str]]) -> str:
        marker = outputs[0][0]
        client.session.cookies.set("domand_bid", marker, domain=".nicovideo.jp")
        time.sleep(0.02)
        return f"https://delivery.domand.nicovideo.jp/{marker}.m3u8"

    for watch_client in watch_clients:
        monkeypatch.setattr(watch_client, "get_hls_content_url", fake_hls_request)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(
                watch_client._get_hls_download_data,  # noqa: SLF001
                object(),
                [[marker]],
            )
            for watch_client, marker in zip(watch_clients, ("first", "second"), strict=True)
        ]
    results = [future.result() for future in futures]

    assert {url.rsplit("/", maxsplit=1)[-1].removesuffix(".m3u8"): cookie for url, cookie in results} == {
        "first": "first",
        "second": "second",
    }


def test_async_hls_worker_finishes_before_cancellation_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancellation cannot leave hidden shared-session work running."""
    watch_client = NicoNico().video.watch
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def delayed_request(
        _watch_data: object,
        _outputs: list[list[str]],
    ) -> tuple[str, str]:
        started.set()
        assert release.wait(timeout=5)
        finished.set()
        return "https://delivery.domand.nicovideo.jp/video.m3u8", "cookie"

    monkeypatch.setattr(watch_client, "_get_hls_download_data", delayed_request)

    async def cancel_request() -> None:
        task = asyncio.create_task(
            watch_client._get_hls_download_data_async(object(), [["video"]]),  # noqa: SLF001
        )
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_request())
    assert finished.is_set()


def test_ffmpeg_command_rejects_untrusted_urls_and_local_file_protocol(
    tmp_path: Path,
) -> None:
    """FFmpeg only receives a trusted HTTPS input and no local-file protocol."""
    client = NicoNico()
    client.session.cookies.set("domand_bid", "download-capability", domain=".nicovideo.jp")
    output_path = tmp_path / "video.mp4"

    command = client.video.watch._build_ffmpeg_command(  # noqa: SLF001
        "https://delivery.domand.nicovideo.jp/hls/video.m3u8",
        str(output_path),
        download_cookie="download-capability",
    )

    assert "-nostdin" in command
    assert "-n" in command
    assert command[command.index("-protocol_whitelist") + 1] == "https,tcp,tls,crypto"
    assert command[command.index("-tls_verify") + 1] == "1"
    assert command[command.index("-rw_timeout") + 1] == "60000000"
    assert command.index("-tls_verify") < command.index("-i")
    assert "-headers" not in command
    assert command[command.index("-cookies") + 1] == (
        "domand_bid=download-capability; Domain=.nicovideo.jp; Path=/; Secure"
    )
    assert command[-1] == str(output_path.resolve())

    client.session.cookies.set("domand_bid", "value; Domain=example.com", domain=".nicovideo.jp")
    with pytest.raises(DownloadError, match="invalid download cookie"):
        client.video.watch._build_ffmpeg_command(  # noqa: SLF001
            "https://delivery.domand.nicovideo.jp/hls/video.m3u8",
            str(output_path),
            download_cookie="value; Domain=example.com",
        )

    with pytest.raises(DownloadError, match="untrusted HLS"):
        client.video.watch._build_ffmpeg_command(  # noqa: SLF001
            "file:///etc/passwd",
            str(output_path),
        )
