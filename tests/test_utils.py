"""Tests for utility helpers."""

from __future__ import annotations

from niconico.utils import (
    add_optional_param,
    extract_video_id_from_url,
    is_niconico_https_url,
    sanitize_path_component,
)


def test_extract_video_id_from_url() -> None:
    """Video IDs are extracted from common watch URLs."""
    assert extract_video_id_from_url("https://www.nicovideo.jp/watch/sm9") == "sm9"
    assert extract_video_id_from_url("https://nico.ms/sm9") == "sm9"
    assert extract_video_id_from_url("watch/12345") == "12345"


def test_sanitize_path_component_removes_traversal_and_reserved_characters() -> None:
    """Remote metadata cannot inject separators, control bytes, or device names."""
    assert sanitize_path_component("/..\\video: title?\n") == "_.._video_ title__"
    assert sanitize_path_component("..") == "_"
    assert sanitize_path_component("CON.txt") == "_CON.txt"
    assert sanitize_path_component("CONIN$.log") == "_CONIN$.log"
    assert sanitize_path_component("COM¹.txt") == "_COM¹.txt"
    assert sanitize_path_component("LPT²") == "_LPT²"
    assert sanitize_path_component("NUL .txt") == "_NUL .txt"
    assert sanitize_path_component("normal title") == "normal title"


def test_sanitize_path_component_replaces_lone_unicode_surrogates() -> None:
    """Escaped malformed metadata cannot trigger UTF-8 encoding failures."""
    assert sanitize_path_component("title\ud800name") == "title_name"


def test_sanitize_path_component_bounds_multibyte_names_deterministically() -> None:
    """Long remote titles fit common component limits without splitting UTF-8."""
    title = "動画" * 100

    sanitized = sanitize_path_component(title)

    maximum_component_bytes = 240
    assert len(sanitized.encode()) <= maximum_component_bytes
    assert sanitized == sanitize_path_component(title)
    assert sanitized != sanitize_path_component(f"{title}別")


def test_is_niconico_https_url_restricts_scheme_and_authority() -> None:
    """Only HTTPS URLs on the canonical service domain are trusted."""
    assert is_niconico_https_url("https://delivery.domand.nicovideo.jp/hls/video.m3u8")
    assert is_niconico_https_url("https://www.nicovideo.jp:443/watch/sm9")
    assert not is_niconico_https_url("http://www.nicovideo.jp/watch/sm9")
    assert not is_niconico_https_url("https://nicovideo.jp.evil.example/watch/sm9")
    assert not is_niconico_https_url("https://nicovideo.jp@evil.example/watch/sm9")
    assert not is_niconico_https_url("file:///etc/passwd")


def test_add_optional_param_skips_none_and_stringifies_values() -> None:
    """Optional params skip None and stringify scalar values."""
    query: dict[str, str] = {}

    add_optional_param(query, "limit", 10)
    add_optional_param(query, "empty", None)
    add_optional_param(query, "site", "nicovideo")

    assert query == {"limit": "10", "site": "nicovideo"}
