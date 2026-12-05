"""Tests for Niconico watch API requests."""

from __future__ import annotations

import pytest

from niconico import NicoNico


def test_get_watch_data_sends_required_client_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """Watch data requests identify the supported NVPC client protocol."""
    client = NicoNico()
    calls: list[str] = []
    request_captured = RuntimeError()

    def capture_request(url: str) -> None:
        calls.append(url)
        raise request_captured

    monkeypatch.setattr(client, "get", capture_request)

    with pytest.raises(RuntimeError):
        client.video.watch.get_watch_data("sm9")

    assert calls == [
        "https://www.nicovideo.jp/watch/sm9?responseType=json&nvpcClientVersion=1",
    ]
