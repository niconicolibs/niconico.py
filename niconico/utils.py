"""Utility functions for niconico module."""

from __future__ import annotations

import hashlib
import re
from urllib.parse import urlparse

_MAX_FILENAME_COMPONENT_BYTES = 240
_TRUNCATION_HASH_LENGTH = 8

_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f\ud800-\udfff]')
_WINDOWS_RESERVED_FILENAMES = {
    "AUX",
    "CON",
    "CONIN$",
    "CONOUT$",
    "NUL",
    "PRN",
    "COM¹",
    "COM²",
    "COM³",
    "LPT¹",
    "LPT²",
    "LPT³",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


def extract_video_id_from_url(url: str) -> str | None:
    """Extract video ID from URL.

    Args:
        url (str): URL to extract video ID from.

    Returns:
        str | None: Extracted video ID or None if not found.
    """
    match = re.search(r"(?:sm|nm|so)?\d+", url)
    if match:
        return match.group(0)
    return None


def sanitize_path_component(value: str) -> str:
    """Return untrusted metadata as one portable filename component."""
    sanitized = _INVALID_FILENAME_CHARS.sub("_", value).strip().rstrip(". ")
    if not sanitized or sanitized in {".", ".."}:
        return "_"
    stem = sanitized.split(".", maxsplit=1)[0].rstrip(" ").upper()
    if stem in _WINDOWS_RESERVED_FILENAMES:
        sanitized = f"_{sanitized}"
    encoded = sanitized.encode()
    if len(encoded) > _MAX_FILENAME_COMPONENT_BYTES:
        digest = hashlib.sha256(encoded).hexdigest()[:_TRUNCATION_HASH_LENGTH]
        prefix_length = _MAX_FILENAME_COMPONENT_BYTES - len(digest) - 1
        prefix = encoded[:prefix_length].decode(errors="ignore")
        sanitized = f"{prefix}~{digest}"
    return sanitized


def is_niconico_https_url(url: str) -> bool:
    """Return whether a URL uses HTTPS on a NicoNico-controlled host."""
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and hostname is not None
        and (hostname == "nicovideo.jp" or hostname.endswith(".nicovideo.jp"))
        and parsed.username is None
        and parsed.password is None
        and port in {None, 443}
    )


def add_optional_param(query: dict[str, str], key: str, value: int | str | None) -> None:
    """Add an optional parameter to the query dict if value is not None."""
    if value is not None:
        query[key] = str(value)


def add_optional_flag(query: dict[str, str], key: str, *, value: bool | None) -> None:
    """Add an optional boolean parameter to the query dict as "true"/"false" if value is not None."""
    if value is not None:
        query[key] = "true" if value else "false"
