"""Tests for CLI credential handling."""

from __future__ import annotations

import argparse
import io
import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING

import niconico.__main__ as cli

if TYPE_CHECKING:
    import pytest


class DummyWatchClient:
    """Return safe stand-ins for CLI quality output."""

    @staticmethod
    def get_watch_data(_video_id: str) -> object:
        """Return opaque watch data whose representation contains a fake secret."""
        return SimpleNamespace(marker="watch-sensitive-value")

    @staticmethod
    def get_outputs(_watch_data: object) -> dict[str, list[str]]:
        """Return one quality choice."""
        return {"high": ["video", "audio"]}


class DummyClient:
    """Capture CLI login without making network requests."""

    def __init__(self) -> None:
        """Initialize the fake client."""
        self.premium = False
        self.received_session: str | None = None
        self.video = SimpleNamespace(watch=DummyWatchClient())

    def login_with_session(self, session: str) -> None:
        """Capture the supplied credential."""
        self.received_session = session


def test_quality_debug_logs_do_not_include_session_or_watch_secrets(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Debug mode must summarize operations rather than serialize credentials."""
    client = DummyClient()
    monkeypatch.setattr(cli, "NicoNico", lambda: client)
    monkeypatch.setenv("NICONICO_USER_SESSION", "session-secret")
    caplog.set_level(logging.DEBUG, logger="niconico.py")

    cli.command_quality(argparse.Namespace(id="sm9", session_stdin=False))

    assert client.received_session == "session-secret"
    assert "session-secret" not in caplog.text
    assert "watch-sensitive-value" not in caplog.text
    assert "NICONICO_USER_SESSION" not in cli.os.environ


def test_session_can_be_read_from_standard_input(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI automation can provide a session without exposing it in argv."""
    monkeypatch.delenv("NICONICO_USER_SESSION", raising=False)
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("session-from-stdin\n"))

    session = cli._consume_session(argparse.Namespace(session_stdin=True))  # noqa: SLF001

    assert session == "session-from-stdin"


def test_explicit_session_stdin_takes_precedence_over_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An explicit credential source overrides and consumes a stale environment value."""
    monkeypatch.setenv("NICONICO_USER_SESSION", "stale-environment-session")
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("explicit-session\n"))

    session = cli._consume_session(argparse.Namespace(session_stdin=True))  # noqa: SLF001

    assert session == "explicit-session"
    assert "NICONICO_USER_SESSION" not in cli.os.environ


def test_empty_explicit_session_stdin_does_not_fall_back_to_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty explicitly selected source cannot authenticate with inherited state."""
    monkeypatch.setenv("NICONICO_USER_SESSION", "inherited-session")
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("\n"))

    session = cli._consume_session(argparse.Namespace(session_stdin=True))  # noqa: SLF001

    assert session is None
    assert "NICONICO_USER_SESSION" not in cli.os.environ
