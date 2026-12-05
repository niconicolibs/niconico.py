"""This module provides a client for watching videos on Niconico."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import math
import os
import re
import secrets
import shutil
import stat
import string
import subprocess
import sys
import tempfile
import time
from numbers import Real
from pathlib import Path
from typing import NoReturn, TypeVar
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

import requests
from pydantic import ValidationError
from requests.cookies import RequestsCookieJar, get_cookie_header

from niconico.base.client import BaseClient
from niconico.decorators import login_required
from niconico.exceptions import CommentAPIError, DownloadError, NicoAPIError, WatchAPIError
from niconico.objects.nvapi import AccessRightsData, NvAPIResponse, ThreadKeyData
from niconico.objects.video.watch import (
    NvCommentAPIData,
    NvCommentAPIResponse,
    StoryboardResponse,
    WatchAPIData,
    WatchAPIErrorData,
    WatchAPIResponse,
    WatchData,
)
from niconico.utils import is_niconico_https_url, sanitize_path_component

_T = TypeVar("_T")
_SAFE_WATCH_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
_NV_COMMENT_HOST = "public.nvcomment.nicovideo.jp"

_INVALID_FFMPEG_TIMEOUT_MESSAGE = "ffmpeg_timeout must be None or a finite positive number"
_WINDOWS_REPARSE_POINT_FLAG = 0x400
_WINDOWS_NAME_SURROGATE_REPARSE_TAG_FLAG = 0x20000000
_WINDOWS_LINK_REPARSE_TAGS = frozenset(
    {
        getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003),
        getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C),
    },
)
_MINIMUM_OPENSSL_SAFE_FFMPEG_MAJOR = 8
_TLS_HOSTNAME_VERIFYING_BACKEND_FLAGS = (
    "--enable-gnutls",
    "--enable-libtls",
)
_OUTPUT_TEMPLATE_FIELD_RE = re.compile(r"%\((?P<name>[A-Za-z0-9_]+)\)s")

_COOKIE_VALUE_CHARACTERS = frozenset(
    string.ascii_letters + string.digits + "!#$%&'()*+-./:<=>?@[]^_`{|}~",
)

_HARD_LINK_FALLBACK_ERRNOS = frozenset(
    {
        errno.EACCES,
        errno.EINVAL,
        errno.EMLINK,
        errno.ENOSYS,
        errno.ENOTSUP,
        errno.EOPNOTSUPP,
        errno.EPERM,
    },
)

_SENSITIVE_CHILD_ENVIRONMENT_KEYS = {
    "FFREPORT",
    "NICONICO_USER_SESSION",
    "NICONICO_TEST_EMAIL",
    "NICONICO_TEST_PASSWORD",
}


def _nested_json_object(value: object, *keys: str) -> dict[str, object] | None:
    """Return a nested JSON object when every path component is an object."""
    current = value
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current if isinstance(current, dict) else None


def _watch_v4_lazy_parameters(payload: object) -> tuple[str, str, str] | None:
    """Extract validated parameters for the Watch V4 lazy endpoint."""
    watch_data = _nested_json_object(payload, "data", "response", "$watchV4", "data")
    client = _nested_json_object(watch_data, "client")
    lazy = _nested_json_object(watch_data, "lazy")
    if client is None or lazy is None:
        return None
    watch_id = client.get("watchId")
    action_track_id = client.get("watchTrackId")
    auth_key = lazy.get("authKey")
    if not (
        isinstance(watch_id, str)
        and _SAFE_WATCH_ID_RE.fullmatch(watch_id) is not None
        and isinstance(action_track_id, str)
        and isinstance(auth_key, str)
        and watch_id
        and action_track_id
        and auth_key
    ):
        return None
    return watch_id, action_track_id, auth_key


def _watch_v4_lazy_response_data(payload: object) -> dict[str, object] | None:
    """Validate the successful body returned by the Watch V4 lazy endpoint."""
    meta = _nested_json_object(payload, "meta")
    if meta is None or meta.get("status") != requests.codes.ok:
        return None
    return _nested_json_object(payload, "data")


def _encoded_watch_id(watch_id: str) -> str:
    """Validate and encode one Watch API video-ID path segment."""
    if _SAFE_WATCH_ID_RE.fullmatch(watch_id) is None:
        raise NicoAPIError(message="Refusing an invalid Watch API video ID.")
    return quote(watch_id, safe="")


def _watch_access_rights_url(watch_id: str, action_track_id: str, resource: str) -> str:
    """Build a fixed-origin access-rights URL from untrusted Watch metadata."""
    encoded_watch_id = _encoded_watch_id(watch_id)
    query = urlencode({"actionTrackId": action_track_id})
    return f"https://nvapi.nicovideo.jp/v1/watch/{encoded_watch_id}/access-rights/{resource}?{query}"


def _nv_comment_threads_url(server: str) -> str:
    """Return the canonical NV comment endpoint for an exact trusted origin."""
    try:
        parsed = urlsplit(server)
        port = parsed.port
    except ValueError as exc:
        raise CommentAPIError(message="Refusing an untrusted comment server URL.") from exc
    if not (
        parsed.scheme == "https"
        and parsed.hostname == _NV_COMMENT_HOST
        and port in {None, 443}
        and parsed.username is None
        and parsed.password is None
        and parsed.path in {"", "/"}
        and not parsed.query
        and not parsed.fragment
    ):
        raise CommentAPIError(message="Refusing an untrusted comment server URL.")
    return f"https://{_NV_COMMENT_HOST}/v1/threads"


def _child_environment() -> dict[str, str]:
    """Copy the environment without credentials known to this package."""
    environment = os.environ.copy()
    for key in _SENSITIVE_CHILD_ENVIRONMENT_KEYS:
        environment.pop(key, None)
    return environment


def _terminate_process(process: subprocess.Popen[bytes]) -> None:
    """Terminate FFmpeg and escalate to a kill after a short grace period."""
    if process.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        process.terminate()
    try:
        process.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        process.wait()


async def _terminate_process_async_impl(process: asyncio.subprocess.Process) -> None:
    """Terminate and reap an asynchronous FFmpeg process."""
    if process.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), timeout=5.0)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()


async def _await_task_completion(
    task: asyncio.Task[_T],
) -> tuple[_T, asyncio.CancelledError | None]:
    """Wait for a shielded task and retain cancellation until it completes."""
    cancellation: asyncio.CancelledError | None = None
    while True:
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError as e:
            if task.cancelled():
                raise
            cancellation = e
        except BaseException as e:
            if cancellation is not None:
                raise cancellation from e
            raise
        else:
            return result, cancellation


async def _terminate_process_async(process: asyncio.subprocess.Process) -> None:
    """Finish FFmpeg cleanup even if the caller is cancelled again."""
    cleanup = asyncio.create_task(_terminate_process_async_impl(process))
    _, cancellation = await _await_task_completion(cleanup)
    if cancellation is not None:
        raise cancellation


def _has_hostname_verifying_tls_backend(configuration: str) -> bool:
    """Detect pre-8 TLS backends that verify certificate hostnames."""
    options = set(configuration.split())
    if "--enable-openssl" in options or "--enable-mbedtls" in options:
        return False
    if any(
        flag in options and flag.replace("--enable-", "--disable-") not in options
        for flag in _TLS_HOSTNAME_VERIFYING_BACKEND_FLAGS
    ):
        return True
    if sys.platform == "win32":
        return "--disable-schannel" not in options
    if sys.platform == "darwin":
        return "--disable-securetransport" not in options
    return False


def _ffmpeg_executable_from_path() -> str | None:
    """Resolve FFmpeg without Windows' implicit current-directory search."""
    if sys.platform != "win32":
        return shutil.which("ffmpeg")

    for raw_directory in os.environ.get("PATH", "").split(os.pathsep):
        directory = raw_directory.strip().strip('"')
        if not directory:
            continue
        directory_path = Path(directory)
        if not directory_path.is_absolute():
            continue
        for filename in ("ffmpeg.exe", "ffmpeg.com"):
            candidate = directory_path / filename
            try:
                if candidate.is_file():
                    return str(candidate)
            except OSError:
                continue
    return None


def _secure_ffmpeg_executable() -> str:
    """Resolve FFmpeg and require hostname-verifying TLS support."""
    executable = _ffmpeg_executable_from_path()
    if executable is None:
        raise DownloadError(message="A secure FFmpeg installation was not found.")
    try:
        executable_path = Path(executable).resolve(strict=True)
    except OSError as e:
        raise DownloadError(message="Unable to verify the installed FFmpeg version.") from e
    if not executable_path.is_file() or (
        sys.platform == "win32" and executable_path.suffix.lower() not in {".com", ".exe"}
    ):
        raise DownloadError(message="FFmpeg must be a native executable file.")
    executable = str(executable_path)
    try:
        version = subprocess.run(  # noqa: S603
            [executable, "-version"],
            capture_output=True,
            check=False,
            env=_child_environment(),
            cwd=str(executable_path.parent),
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=10.0,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise DownloadError(message="Unable to verify the installed FFmpeg version.") from e
    match = re.match(r"ffmpeg version (\d+)(?:[.\s-])", version.stdout, re.IGNORECASE)
    major_version = int(match.group(1)) if match is not None else None
    has_safe_tls_backend = _has_hostname_verifying_tls_backend(version.stdout)
    if version.returncode != 0 or (
        not has_safe_tls_backend and (major_version is None or major_version < _MINIMUM_OPENSSL_SAFE_FFMPEG_MAJOR)
    ):
        raise DownloadError(
            message=(
                "Secure downloads require FFmpeg 8 or newer, or an older FFmpeg "
                "build using an approved hostname-verifying TLS backend."
            ),
        )
    return executable


async def _secure_ffmpeg_executable_async() -> str:
    """Finish the bounded FFmpeg probe before propagating cancellation."""
    probe = asyncio.create_task(asyncio.to_thread(_secure_ffmpeg_executable))
    executable, cancellation = await _await_task_completion(probe)
    if cancellation is not None:
        raise cancellation
    return executable


def _validate_ffmpeg_timeout(timeout: float | None) -> float | None:
    """Require an optional finite, positive FFmpeg deadline."""
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, Real):
        raise ValueError(_INVALID_FFMPEG_TIMEOUT_MESSAGE)  # noqa: TRY004
    validated_timeout = float(timeout)
    if not math.isfinite(validated_timeout) or validated_timeout <= 0:
        raise ValueError(_INVALID_FFMPEG_TIMEOUT_MESSAGE)
    return validated_timeout


def _is_link_or_reparse_point(path: Path) -> bool:
    """Return whether a path redirects through a link-like filesystem object."""
    try:
        path_stat = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(path_stat.st_mode):
        return True
    file_attributes = getattr(path_stat, "st_file_attributes", 0)
    if not file_attributes & _WINDOWS_REPARSE_POINT_FLAG:
        return False
    reparse_tag = getattr(path_stat, "st_reparse_tag", None)
    return (
        reparse_tag is None
        or reparse_tag in _WINDOWS_LINK_REPARSE_TAGS
        or bool(reparse_tag & _WINDOWS_NAME_SURROGATE_REPARSE_TAG_FLAG)
    )


def _temporary_download_path(destination: Path, suffix: str) -> Path:
    """Create an output path inside a private same-filesystem directory."""
    try:
        temporary_directory = Path(tempfile.mkdtemp(prefix=".niconico-", dir=destination.parent))
    except OSError as e:
        raise DownloadError(message="Failed to allocate a temporary download directory.") from e
    return temporary_directory / f"download{suffix}"


def _prepare_temporary_download(destination: Path, suffix: str) -> Path:
    """Validate a destination and allocate private same-filesystem staging."""
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists() or destination.is_symlink():
            raise DownloadError(message="The video file already exists.")
    except OSError as e:
        raise DownloadError(message="Failed to prepare the video destination.") from e
    return _temporary_download_path(destination, suffix)


def _cleanup_temporary_download(temporary: Path) -> None:
    """Best-effort removal of private download staging."""
    with contextlib.suppress(OSError):
        temporary.unlink()
    with contextlib.suppress(OSError):
        temporary.parent.rmdir()


async def _cleanup_temporary_download_async(temporary: Path) -> None:
    """Remove staging off-loop even if cancellation is repeated."""
    cleanup = asyncio.create_task(asyncio.to_thread(_cleanup_temporary_download, temporary))
    _, cancellation = await _await_task_completion(cleanup)
    if cancellation is not None:
        raise cancellation


async def _prepare_temporary_download_async(destination: Path, suffix: str) -> Path:
    """Allocate staging off-loop and avoid leaking it when setup is cancelled."""
    setup = asyncio.create_task(
        asyncio.to_thread(_prepare_temporary_download, destination, suffix),
    )
    temporary, cancellation = await _await_task_completion(setup)
    if cancellation is not None:
        try:
            await _cleanup_temporary_download_async(temporary)
        except BaseException as e:
            raise cancellation from e
        raise cancellation
    return temporary


def _copy_download_exclusive(
    temporary: Path,
    destination: Path,
    expected_size: int,
) -> tuple[int, int]:
    """Copy to a newly created destination and return its open-file identity."""
    destination_created = False
    completed = False
    installed_identity: tuple[int, int] | None = None
    try:
        with temporary.open("rb") as source, destination.open("xb") as target:
            destination_created = True
            initial_stat = os.fstat(target.fileno())
            installed_identity = initial_stat.st_dev, initial_stat.st_ino
            if not stat.S_ISREG(initial_stat.st_mode):
                raise DownloadError(message="The copied download path is not a regular file.")
            shutil.copyfileobj(source, target)
            target.flush()
            final_stat = os.fstat(target.fileno())
            if (final_stat.st_dev, final_stat.st_ino) != installed_identity or final_stat.st_size != expected_size:
                raise DownloadError(message="The copied download file changed unexpectedly.")
        completed = True
        return installed_identity
    finally:
        if destination_created and not completed:
            if installed_identity is None:
                with contextlib.suppress(FileNotFoundError):
                    destination.unlink()
            else:
                _remove_installed_download(destination, installed_identity)


def _install_download(temporary: Path, destination: Path) -> tuple[int, int]:
    """Install a regular temporary file and return its filesystem identity."""
    try:
        source_stat = temporary.lstat()
    except OSError as e:
        raise DownloadError(message="The temporary download file is unavailable.") from e
    if not stat.S_ISREG(source_stat.st_mode):
        raise DownloadError(message="The temporary download path is not a regular file.")
    try:
        os.link(temporary, destination, follow_symlinks=False)
    except FileExistsError as e:
        raise DownloadError(message="The video file already exists.") from e
    except OSError as e:
        if e.errno not in _HARD_LINK_FALLBACK_ERRNOS:
            raise DownloadError(message="Failed to install the downloaded video safely.") from e
        try:
            return _copy_download_exclusive(temporary, destination, source_stat.st_size)
        except FileExistsError as copy_error:
            raise DownloadError(message="The video file already exists.") from copy_error
        except OSError as copy_error:
            raise DownloadError(message="Failed to install the downloaded video safely.") from copy_error
    return source_stat.st_dev, source_stat.st_ino


def _remove_installed_download(destination: Path, identity: tuple[int, int]) -> None:
    """Remove a committed download only while it retains the installed identity."""
    try:
        destination_stat = destination.lstat()
    except FileNotFoundError:
        return
    except OSError:
        # The destination parent is a trusted boundary. Preserve transactional
        # cancellation if metadata lookup fails after this process created it.
        destination.unlink()
        return
    if (destination_stat.st_dev, destination_stat.st_ino) != identity:
        raise DownloadError(message="The installed download changed during cancellation cleanup.")
    destination.unlink()


async def _rollback_installed_download_async(
    destination: Path,
    installed_identity: tuple[int, int],
    cancellation: asyncio.CancelledError,
) -> NoReturn:
    """Roll back an installed output before propagating cancellation."""
    rollback = asyncio.create_task(
        asyncio.to_thread(_remove_installed_download, destination, installed_identity),
    )
    try:
        _, rollback_cancellation = await _await_task_completion(rollback)
    except BaseException as e:
        raise cancellation from e
    raise rollback_cancellation or cancellation


async def _install_download_async(temporary: Path, destination: Path) -> None:
    """Commit and clean staging before reporting success or cancellation."""
    install = asyncio.create_task(asyncio.to_thread(_install_download, temporary, destination))
    installed_identity, cancellation = await _await_task_completion(install)
    if cancellation is not None:
        await _rollback_installed_download_async(destination, installed_identity, cancellation)

    cleanup = asyncio.create_task(asyncio.to_thread(_cleanup_temporary_download, temporary))
    _, cleanup_cancellation = await _await_task_completion(cleanup)
    if cleanup_cancellation is not None:
        await _rollback_installed_download_async(
            destination,
            installed_identity,
            cleanup_cancellation,
        )


def _storyboard_image_url(storyboard_url: str, image_name: str) -> str:
    """Replace only the final URL path component with an encoded image name."""
    parsed = urlsplit(storyboard_url)
    parent_path, separator, _ = parsed.path.rpartition("/")
    image_path = f"{parent_path}{separator or '/'}{quote(image_name, safe='')}"
    image_url = urlunsplit((parsed.scheme, parsed.netloc, image_path, parsed.query, ""))
    if not is_niconico_https_url(image_url):
        raise DownloadError(message="Refusing an untrusted storyboard image URL.")
    return image_url


def _cookie_value_for_url(
    cookie_jar: RequestsCookieJar,
    name: str,
    url: str,
) -> str | None:
    """Select one named cookie that Requests would send to a trusted URL."""
    if not is_niconico_https_url(url):
        raise DownloadError(message="Refusing to select a cookie for an untrusted HLS URL.")
    request = requests.Request("GET", url).prepare()
    matches: list[str] = []
    for cookie in cookie_jar:
        cookie_domain = cookie.domain.lower().lstrip(".")
        cookie_value = cookie.value
        if (
            cookie.name != name
            or not isinstance(cookie_value, str)
            or not cookie_domain
            or (cookie_domain != "nicovideo.jp" and not cookie_domain.endswith(".nicovideo.jp"))
        ):
            continue
        isolated_jar = RequestsCookieJar()
        isolated_jar.set_cookie(cookie)
        if get_cookie_header(isolated_jar, request) is not None:
            matches.append(cookie_value)
    if len(matches) > 1:
        raise DownloadError(message="Multiple download cookies apply to the HLS URL.")
    return matches[0] if matches else None


def _validate_output_template(template: str, values: dict[str, str]) -> None:
    """Permit only substitutions that cannot transform sanitized metadata."""
    cursor = 0
    while (marker := template.find("%", cursor)) != -1:
        if template.startswith("%%", marker):
            cursor = marker + 2
            continue
        match = _OUTPUT_TEMPLATE_FIELD_RE.match(template, marker)
        if match is None or match.group("name") not in values:
            raise DownloadError(
                message=("Output templates may use only %% and plain %(field)s placeholders."),
            )
        cursor = match.end()


def _format_output_path(
    template: str,
    watch_data: WatchData,
    *,
    extension: str | None = None,
) -> str:
    """Substitute only sanitized remote metadata into an output template."""
    values = {
        "id": str(watch_data.video.id_),
        "title": watch_data.video.title,
        "owner": watch_data.owner.nickname if watch_data.owner else "Unknown",
        "owner_id": str(watch_data.owner.id_) if watch_data.owner else "0",
        "timestamp": str(int(time.time())),
    }
    if extension is not None:
        values["ext"] = extension
    sanitized_values = {key: sanitize_path_component(value) for key, value in values.items()}
    _validate_output_template(template, sanitized_values)
    return template % sanitized_values


class VideoWatchClient(BaseClient):
    """A client for watching videos on Niconico."""

    def _get_hls_download_data(
        self,
        watch_data: WatchData,
        outputs: list[list[str]],
    ) -> tuple[str | None, str | None]:
        """Acquire an HLS URL and its matching cookie as one session operation."""
        with self.niconico._session_lock:  # noqa: SLF001
            content_url = self.get_hls_content_url(watch_data, outputs)
            download_cookie = (
                _cookie_value_for_url(
                    self.niconico.session.cookies,
                    "domand_bid",
                    content_url,
                )
                if content_url is not None
                else None
            )
        return content_url, download_cookie

    async def _get_hls_download_data_async(
        self,
        watch_data: WatchData,
        outputs: list[list[str]],
    ) -> tuple[str | None, str | None]:
        """Complete session access before propagating asynchronous cancellation."""
        request = asyncio.create_task(
            asyncio.to_thread(self._get_hls_download_data, watch_data, outputs),
        )
        result, cancellation = await _await_task_completion(request)
        if cancellation is not None:
            raise cancellation
        return result

    def _build_ffmpeg_command(
        self,
        hls_content_url: str,
        output_path: str,
        *,
        download_cookie: str | None = None,
        executable: str = "ffmpeg",
    ) -> list[str]:
        """Build a safe FFmpeg command argument list."""
        if not is_niconico_https_url(hls_content_url):
            raise DownloadError(message="Refusing an untrusted HLS content URL.")
        command = [executable, "-nostdin", "-n"]
        if download_cookie is not None:
            if not download_cookie or not set(download_cookie) <= _COOKIE_VALUE_CHARACTERS:
                raise DownloadError(message="Refusing an invalid download cookie.")
            scoped_cookie = f"domand_bid={download_cookie}; Domain=.nicovideo.jp; Path=/; Secure"
            command.extend(["-cookies", scoped_cookie])
        command.extend(
            [
                "-protocol_whitelist",
                "https,tcp,tls,crypto",
                "-tls_verify",
                "1",
                "-rw_timeout",
                "60000000",
                "-i",
                hls_content_url,
                "-c",
                "copy",
                str(Path(output_path).absolute()),
            ],
        )
        return command

    def _get_watch_v4_lazy_data(self, payload: object) -> dict[str, object] | None:
        """Fetch optional metadata moved to the Watch V4 lazy endpoint."""
        parameters = _watch_v4_lazy_parameters(payload)
        if parameters is None:
            return None
        watch_id, action_track_id, auth_key = parameters
        try:
            lazy_response = self.niconico.post(
                f"https://nvapi.nicovideo.jp/v4/watch/lazy/{quote(watch_id, safe='')}",
                json={"actionTrackId": action_track_id, "keyToken": auth_key},
                allow_redirects=False,
            )
        except requests.RequestException:
            return None
        if lazy_response.status_code != requests.codes.ok:
            return None
        try:
            lazy_payload = lazy_response.json()
        except ValueError:
            return None
        return _watch_v4_lazy_response_data(lazy_payload)

    def get_watch_data(self, video_id: str) -> WatchData:
        """Get the watch data of a video.

        Args:
            video_id: The ID of the video.

        Returns:
            WatchData | WatchResponseError: The watch data of the video if successful, WatchResponseError
        """
        encoded_video_id = _encoded_watch_id(video_id)
        res = self.niconico.get(
            f"https://www.nicovideo.jp/watch/{encoded_video_id}?responseType=json&nvpcClientVersion=1",
        )
        payload = res.json()
        if res.status_code == requests.codes.ok:
            lazy_data = self._get_watch_v4_lazy_data(payload)
            try:
                res_cls_data = WatchAPIResponse[WatchAPIData].model_validate(
                    payload,
                    context={"watchV4LazyData": lazy_data},
                )
            except ValidationError:
                if lazy_data is None:
                    raise
                res_cls_data = WatchAPIResponse[WatchAPIData].model_validate(payload)
            return res_cls_data.data.response
        res_cls_error = WatchAPIResponse[WatchAPIErrorData].model_validate(payload)
        raise WatchAPIError(response=res_cls_error.data.response)

    def generate_action_track_id(self) -> str:
        """Generate a random action track ID.

        Returns:
            str: The generated action track ID.
        """
        fh_chars = string.ascii_letters + string.digits
        fh = "".join(secrets.choice(fh_chars) for _ in range(10))
        lh = int(time.time() * 1000)
        return f"{fh}_{lh}"

    def get_outputs(self, watch_data: WatchData, *, audio_only: bool = False) -> dict[str, list[str]]:
        """Get the outputs of a video.

        Args:
            watch_data: The watch data of the video.
            audio_only: Whether to get the audio only.

        Returns:
            dict[str, list[str]]: The outputs of the video.
        """
        outputs: dict[str, list[str]] = {}
        top_audio_id = None
        top_audio_quality = -1
        for audio in watch_data.media.domand.audios:
            if audio.is_available and audio.quality_level > top_audio_quality:
                top_audio_id = audio.id_
                top_audio_quality = audio.quality_level
        if top_audio_id is None:
            return outputs
        for video in watch_data.media.domand.videos:
            if video.is_available:
                outputs[video.label] = [top_audio_id] if audio_only else [video.id_, top_audio_id]
        return outputs

    def get_hls_content_url(self, watch_data: WatchData, outputs: list[list[str]]) -> str | None:
        """Get the HLS content URL of a video.

        Args:
            watch_data: The watch data of the video.
            outputs: The outputs. e.g.: [video_id, audio_id][]

        Returns:
            str | None: The HLS content URL of the video if successful, None otherwise.
        """
        request_url = _watch_access_rights_url(
            watch_data.client.watch_id,
            watch_data.client.watch_track_id,
            "hls",
        )
        access_right_key = watch_data.media.domand.access_right_key
        res = self.niconico.post(
            request_url,
            json={"outputs": outputs},
            headers={"X-Access-Right-Key": access_right_key},
            allow_redirects=False,
        )
        if res.status_code == requests.codes.created:
            res_cls = NvAPIResponse[AccessRightsData](**res.json())
            if res_cls.data is not None:
                return res_cls.data.content_url
        return None

    @login_required(premium=True)
    def get_storyboard_url(self, watch_data: WatchData) -> str | None:
        """Get the storyboards URL of a video.

        Args:
            watch_data: The watch data of the video.

        Returns:
            str | None: The storyboards URL of the video if successful, None otherwise.
        """
        if not watch_data.media.domand.is_storyboard_available:
            return None
        request_url = _watch_access_rights_url(
            watch_data.client.watch_id,
            watch_data.client.watch_track_id,
            "storyboard",
        )
        access_right_key = watch_data.media.domand.access_right_key
        res = self.niconico.post(
            request_url,
            headers={"X-Access-Right-Key": access_right_key},
            allow_redirects=False,
        )
        if res.status_code == requests.codes.created:
            res_cls = NvAPIResponse[AccessRightsData](**res.json())
            if res_cls.data is not None:
                return res_cls.data.content_url
        return None

    @login_required(premium=True)
    def download_storyboards(self, watch_data: WatchData, output_path: str) -> str:
        """Download the storyboards of a video.

        Args:
            watch_data: The watch data of the video.
            output_path: The folder path to save the storyboards.

        Returns:
            str: The path of the downloaded storyboards.
        """
        storyboard_url = self.get_storyboard_url(watch_data)
        if storyboard_url is None:
            raise NicoAPIError(message="Failed to get the storyboards URL.")
        if not is_niconico_https_url(storyboard_url):
            raise DownloadError(message="Refusing an untrusted storyboard URL.")
        output_path = _format_output_path(output_path, watch_data)
        res = self.niconico.get(storyboard_url)
        if res.status_code == requests.codes.ok:
            res_cls = StoryboardResponse(**res.json())
            output_dir = Path(output_path)
            if _is_link_or_reparse_point(output_dir):
                raise DownloadError(message="The storyboard output directory cannot be a link.")
            output_dir.mkdir(parents=True, exist_ok=True)
            if _is_link_or_reparse_point(output_dir):
                raise DownloadError(message="The storyboard output directory changed unexpectedly.")
            storyboard_path = output_dir / "storyboard.json"
            try:
                with storyboard_path.open(mode="x", encoding="utf-8") as file:
                    file.write(res.text)
            except FileExistsError as e:
                raise DownloadError(message="The storyboard.json file already exists.") from e
            for image in res_cls.images:
                image_url = _storyboard_image_url(storyboard_url, image.url)
                image_res = self.niconico.get(image_url)
                if image_res.status_code == requests.codes.ok:
                    image_path = output_dir / f"{sanitize_path_component(image.url)}.jpg"
                    try:
                        with image_path.open(mode="xb") as file:
                            file.write(image_res.content)
                    except FileExistsError as e:
                        raise DownloadError(message=f"The storyboard image already exists: {image.url}") from e
                else:
                    raise DownloadError(message=f"Failed to download the storyboard image: {image.url}")
        else:
            raise DownloadError(message="Failed to download the storyboards.")
        return output_path

    def download_video(
        self,
        watch_data: WatchData,
        output_label: str,
        output_path: str = "%(title)s.%(ext)s",
        *,
        audio_only: bool = False,
        ffmpeg_timeout: float | None = None,
    ) -> str:
        """Download a video.

        Args:
            watch_data: The watch data of the video.
            output_label: The output label of the video.
            output_path: The path to save the video.
            audio_only: Whether to download the audio only.
            ffmpeg_timeout: Maximum FFmpeg runtime in seconds. None disables the deadline.

        Returns:
            str: The path of the downloaded video.
        """
        ffmpeg_timeout = _validate_ffmpeg_timeout(ffmpeg_timeout)
        outputs = self.get_outputs(watch_data, audio_only=audio_only)
        if output_label not in outputs:
            raise DownloadError(message="The output label is not available.")
        hls_content_url, download_cookie = self._get_hls_download_data(
            watch_data,
            [outputs[output_label]],
        )
        if hls_content_url is None:
            raise NicoAPIError(message="Failed to get the HLS content URL.")
        extension = "m4a" if audio_only else "mp4"
        output_path = _format_output_path(
            output_path,
            watch_data,
            extension=extension,
        )
        destination = Path(output_path)
        ffmpeg_executable = _secure_ffmpeg_executable()
        temporary = _prepare_temporary_download(
            destination,
            destination.suffix or f".{extension}",
        )
        try:
            command = self._build_ffmpeg_command(
                hls_content_url,
                str(temporary),
                download_cookie=download_cookie,
                executable=ffmpeg_executable,
            )
            with subprocess.Popen(  # noqa: S603
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=_child_environment(),
                cwd=str(Path(ffmpeg_executable).parent),
            ) as process:
                try:
                    return_code = process.wait(timeout=ffmpeg_timeout)
                except subprocess.TimeoutExpired as e:
                    _terminate_process(process)
                    raise DownloadError(message="The video download timed out.") from e
                except BaseException:
                    _terminate_process(process)
                    raise
                if return_code != 0:
                    raise DownloadError(message="Failed to download the video.")
            _install_download(temporary, destination)
        except OSError as e:
            raise DownloadError(message="Failed to download the video.") from e
        finally:
            _cleanup_temporary_download(temporary)
        return output_path

    async def download_video_async(
        self,
        watch_data: WatchData,
        output_label: str,
        output_path: str = "%(title)s.%(ext)s",
        *,
        audio_only: bool = False,
        ffmpeg_timeout: float | None = None,
    ) -> str:
        """Asynchronously download a video.

        Args:
            watch_data: The watch data of the video.
            output_label: The output label of the video.
            output_path: The path to save the video.
            audio_only: Whether to download the audio only.
            ffmpeg_timeout: Maximum FFmpeg runtime in seconds. None disables the deadline.

        Returns:
            str: The path of the downloaded video.
        """
        ffmpeg_timeout = _validate_ffmpeg_timeout(ffmpeg_timeout)
        outputs = self.get_outputs(watch_data, audio_only=audio_only)
        if output_label not in outputs:
            raise DownloadError(message="The output label is not available.")
        hls_content_url, download_cookie = await self._get_hls_download_data_async(
            watch_data,
            [outputs[output_label]],
        )
        if hls_content_url is None:
            raise NicoAPIError(message="Failed to get the HLS content URL.")
        extension = "m4a" if audio_only else "mp4"
        output_path = _format_output_path(
            output_path,
            watch_data,
            extension=extension,
        )
        destination = Path(output_path)
        ffmpeg_executable = await _secure_ffmpeg_executable_async()
        temporary = await _prepare_temporary_download_async(
            destination,
            destination.suffix or f".{extension}",
        )
        cleanup_required = True
        try:
            command = self._build_ffmpeg_command(
                hls_content_url,
                str(temporary),
                download_cookie=download_cookie,
                executable=ffmpeg_executable,
            )
            try:
                process = await asyncio.create_subprocess_exec(
                    *command,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                    env=_child_environment(),
                    cwd=str(Path(ffmpeg_executable).parent),
                )
            except OSError as e:
                raise DownloadError(message="Failed to download the video.") from e
            try:
                return_code = await asyncio.wait_for(process.wait(), timeout=ffmpeg_timeout)
            except TimeoutError as e:
                await _terminate_process_async(process)
                raise DownloadError(message="The video download timed out.") from e
            except BaseException:
                await _terminate_process_async(process)
                raise
            if return_code != 0:
                raise DownloadError(message="Failed to download the video.")
            await _install_download_async(temporary, destination)
            cleanup_required = False
        finally:
            if cleanup_required:
                await _cleanup_temporary_download_async(temporary)
        return output_path

    def get_thread_key(self, video_id: str) -> str | None:
        """Get the thread key of a video.

        Args:
            video_id: The ID of the video.

        Returns:
            str: The thread key of the video.
        """
        encoded_video_id = _encoded_watch_id(video_id)
        query = urlencode({"videoId": encoded_video_id})
        res = self.niconico.get(f"https://nvapi.nicovideo.jp/v1/comment/keys/thread?{query}")
        if res.status_code == requests.codes.ok:
            res_cls = NvAPIResponse[ThreadKeyData](**res.json())
            if res_cls.data is not None:
                return res_cls.data.thread_key
        return None

    def get_comments(
        self,
        watch_data: WatchData,
        *,
        when: int | None = None,
        thread_key: str | None = None,
    ) -> NvCommentAPIData | None:
        """Get the comments of a video.

        Args:
            watch_data: The watch data of the video.
            when: The time to get the comments.
            thread_key: The thread key of the video.

        Returns:
            list[Any]: The comments of the video.
        """
        payload = {
            "threadKey": watch_data.comment.nv_comment.thread_key,
            "params": watch_data.comment.nv_comment.params.model_dump(by_alias=True),
            "additionals": {},
        }
        if when is not None:
            payload["additionals"] = {"when": when}
        if thread_key is not None:
            payload["threadKey"] = thread_key
        comment_url = _nv_comment_threads_url(watch_data.comment.nv_comment.server)
        res = self.niconico.post(
            comment_url,
            data=json.dumps(payload),
            allow_redirects=False,
        )
        res_cls = NvCommentAPIResponse(**res.json())
        if res_cls.meta.status == requests.codes.ok:
            return res_cls.data
        raise CommentAPIError(message=res_cls.meta.error_code)
