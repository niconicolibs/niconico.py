"""Tests for core HTTP helpers."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest
import requests

from niconico import NicoNico
from niconico.exceptions import LoginFailureError


class DummySession:
    """Capture requests issued by NicoNico."""

    def __init__(self) -> None:
        """Initialize captured request storage."""
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str],
        timeout: float | tuple[float, float] | None,
    ) -> object:
        """Capture a GET request."""
        self.calls.append(("GET", url, {"headers": headers, "timeout": timeout}))
        return object()

    def post(
        self,
        url: str,
        *,
        headers: dict[str, str],
        data: object | None = None,
        json: object | None = None,
        timeout: float | tuple[float, float] | None = None,
        allow_redirects: bool = True,
    ) -> object:
        """Capture a POST request."""
        self.calls.append(
            (
                "POST",
                url,
                {
                    "headers": headers,
                    "data": data,
                    "json": json,
                    "timeout": timeout,
                    "allow_redirects": allow_redirects,
                },
            ),
        )
        return object()

    def put(
        self,
        url: str,
        *,
        headers: dict[str, str],
        data: object | None = None,
        json: object | None = None,
        timeout: float | tuple[float, float] | None = None,
    ) -> object:
        """Capture a PUT request."""
        self.calls.append(("PUT", url, {"headers": headers, "data": data, "json": json, "timeout": timeout}))
        return object()

    def delete(
        self,
        url: str,
        *,
        headers: dict[str, str],
        timeout: float | tuple[float, float] | None,
    ) -> object:
        """Capture a DELETE request."""
        self.calls.append(("DELETE", url, {"headers": headers, "timeout": timeout}))
        return object()


def test_get_sets_frontend_headers_and_allows_overrides() -> None:
    """GET requests include NvAPI headers and preserve explicit overrides."""
    client = NicoNico()
    session = DummySession()
    client.session = session  # type: ignore[assignment]

    client.get("https://nvapi.nicovideo.jp/v1/videos?watchIds=sm9", headers={"X-Test": "1"})

    method, url, kwargs = session.calls[0]
    assert method == "GET"
    assert url == "https://nvapi.nicovideo.jp/v1/videos?watchIds=sm9"
    assert kwargs["headers"]["User-Agent"] == "niconico.py"
    assert kwargs["headers"]["X-Frontend-Id"] == "6"
    assert "Host" not in kwargs["headers"]
    assert kwargs["headers"]["X-Test"] == "1"
    assert kwargs["timeout"] == (10.0, 60.0)


def test_post_sends_json_when_provided() -> None:
    """POST requests choose JSON payloads when supplied."""
    client = NicoNico()
    session = DummySession()
    client.session = session  # type: ignore[assignment]

    payload = {"outputs": [["video", "audio"]]}
    client.post("https://nvapi.nicovideo.jp/v1/watch/sm9/access-rights/hls", json=payload)

    method, _, kwargs = session.calls[0]
    assert method == "POST"
    assert kwargs["json"] == payload
    assert kwargs["data"] is None
    assert kwargs["allow_redirects"] is True
    assert kwargs["headers"]["X-Niconico-Language"] == "ja-jp"


def test_post_can_disable_redirects_for_json_and_data() -> None:
    """Sensitive POST callers can prevent Requests from replaying either body type."""
    client = NicoNico()
    session = DummySession()
    client.session = session  # type: ignore[assignment]

    client.post(
        "https://nvapi.nicovideo.jp/v4/watch/lazy/sm9",
        json={"keyToken": "fixture-token"},
        allow_redirects=False,
    )
    client.post(
        "https://public.nvcomment.nicovideo.jp/v1/threads",
        data="fixture-thread-key",
        allow_redirects=False,
    )

    assert [call[0] for call in session.calls] == ["POST", "POST"]
    assert session.calls[0][2]["json"] == {"keyToken": "fixture-token"}
    assert session.calls[1][2]["data"] == "fixture-thread-key"
    assert all(call[2]["allow_redirects"] is False for call in session.calls)


def test_put_sends_form_data_when_json_is_absent() -> None:
    """PUT requests send form data by default."""
    client = NicoNico()
    session = DummySession()
    client.session = session  # type: ignore[assignment]

    payload = {"name": "new name"}
    client.put("https://nvapi.nicovideo.jp/v1/users/me/mylists/1", data=payload)

    method, url, kwargs = session.calls[0]
    assert method == "PUT"
    assert url == "https://nvapi.nicovideo.jp/v1/users/me/mylists/1"
    assert kwargs["data"] == payload
    assert kwargs["json"] is None
    assert kwargs["headers"]["X-Niconico-Language"] == "ja-jp"


class DummyCookie:
    """A minimal stand-in for a cookie in a browser cookie jar."""

    def __init__(
        self,
        name: str,
        value: str,
        *,
        domain: str = ".nicovideo.jp",
        path: str = "/",
        secure: bool | int = True,
        expires: float | None = None,
    ) -> None:
        """Initialize the cookie attributes used for validation."""
        self.name = name
        self.value = value
        self.domain = domain
        self.path = path
        self.secure = secure
        self.expires = expires


def test_login_with_mail_is_deprecated_and_refuses() -> None:
    """The removed mail login raises instead of sending credentials anywhere."""
    client = NicoNico()

    with (
        pytest.warns(DeprecationWarning, match="no longer supported"),
        pytest.raises(LoginFailureError) as excinfo,
    ):
        client.login_with_mail("sample@example.com", "password")

    assert "login_with_browser_cookies" in str(excinfo.value)
    assert client.logined is False


def test_extract_session_cookie_finds_the_session() -> None:
    """The session cookie is picked out of the jar."""
    cookies = [
        DummyCookie("nicosid", "1"),
        DummyCookie("user_session", "user_session_sample"),
    ]

    assert NicoNico._extract_session_cookie(cookies) == "user_session_sample"  # noqa: SLF001


def test_extract_session_cookie_accepts_integer_secure_flag() -> None:
    """Browser cookie readers may expose SQLite secure flags as integer one."""
    cookies = [DummyCookie("user_session", "user_session_sample", secure=1)]

    assert NicoNico._extract_session_cookie(cookies) == "user_session_sample"  # noqa: SLF001


def test_extract_session_cookie_ignores_empty_and_unrelated_cookies() -> None:
    """An empty or missing session cookie yields None."""
    assert NicoNico._extract_session_cookie([DummyCookie("user_session", "")]) is None  # noqa: SLF001
    assert NicoNico._extract_session_cookie([DummyCookie("nicosid", "1")]) is None  # noqa: SLF001
    assert NicoNico._extract_session_cookie([]) is None  # noqa: SLF001


def test_extract_session_cookie_rejects_untrusted_cookie_attributes() -> None:
    """Only a secure, unexpired cookie on the canonical domain and path is accepted."""
    cookies = [
        DummyCookie("user_session", "attacker", domain="nicovideo.jp.evil.example"),
        DummyCookie("user_session", "insecure", secure=False),
        DummyCookie("user_session", "wrong-path", path="/watch"),
        DummyCookie("user_session", "expired", expires=time.time() - 1),
    ]

    assert NicoNico._extract_session_cookie(cookies) is None  # noqa: SLF001


def test_login_with_session_scopes_cookie_to_secure_nicovideo_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A manually supplied session must never be attached to other hosts or plain HTTP."""
    client = NicoNico()
    client.session.cookies.set("user_session", "legacy-domainless-token")
    response = SimpleNamespace(
        url="https://www.nicovideo.jp/",
        headers={"x-niconico-authflag": "1"},
        raise_for_status=lambda: None,
    )
    monkeypatch.setattr(client.session, "get", lambda _url, **_kwargs: response)

    client.login_with_session("secret-token")

    assert client.get_user_session() == "secret-token"
    expected = {
        "https://www.nicovideo.jp/": "user_session=secret-token",
        "https://account.nicovideo.jp/": "user_session=secret-token",
        "https://example.com/": None,
        "http://www.nicovideo.jp/": None,
    }
    for url, expected_cookie in expected.items():
        prepared = client.session.prepare_request(requests.Request("GET", url))
        assert prepared.headers.get("Cookie") == expected_cookie


def test_login_with_session_rejects_error_status_even_with_auth_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An auth-like header on an HTTP error cannot establish a session."""
    client = NicoNico()

    def raise_for_status() -> None:
        message = "server error"
        raise requests.HTTPError(message)

    response = SimpleNamespace(
        url="https://www.nicovideo.jp/",
        headers={"x-niconico-authflag": "3"},
        raise_for_status=raise_for_status,
    )
    monkeypatch.setattr(client.session, "get", lambda _url, **_kwargs: response)

    with pytest.raises(requests.HTTPError, match="server error"):
        client.login_with_session("unvalidated-token")

    assert client.logined is False
    assert client.premium is False
    assert client.get_user_session() is None


def test_login_with_session_clears_unvalidated_cookie_after_request_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed validation request cannot leave a supplied credential installed."""
    client = NicoNico()

    def time_out(*_args: object, **_kwargs: object) -> None:
        message = "validation timed out"
        raise requests.Timeout(message)

    monkeypatch.setattr(client.session, "get", time_out)

    with pytest.raises(requests.Timeout, match="validation timed out"):
        client.login_with_session("unvalidated-token")

    assert client.logined is False
    assert client.get_user_session() is None


def test_logout_keeps_local_session_when_remote_revocation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed remote logout leaves the token available for a retry."""
    client = NicoNico()
    client.logined = True
    client.premium = True
    client.session.cookies.set(
        "user_session",
        "secret-token",
        domain=".nicovideo.jp",
        path="/",
        secure=True,
    )

    def fail_logout(*_args: object, **_kwargs: object) -> SimpleNamespace:
        client._clear_session_cookies()  # noqa: SLF001

        def raise_for_status() -> None:
            message = "failed"
            raise requests.HTTPError(message)

        return SimpleNamespace(raise_for_status=raise_for_status)

    monkeypatch.setattr(client.session, "get", fail_logout)

    with pytest.raises(requests.HTTPError, match="failed"):
        client.logout()

    assert client.logined is True
    assert client.premium is True
    assert client.get_user_session() == "secret-token"


def test_logout_clears_session_after_remote_success(monkeypatch: pytest.MonkeyPatch) -> None:
    """A successful remote logout clears local authentication state."""
    client = NicoNico()
    client.logined = True
    client.premium = True
    client.session.cookies.set(
        "user_session",
        "secret-token",
        domain=".nicovideo.jp",
        path="/",
        secure=True,
    )
    response = SimpleNamespace(raise_for_status=lambda: None)
    monkeypatch.setattr(client.session, "get", lambda *_args, **_kwargs: response)

    client.logout()

    assert client.logined is False
    assert client.premium is False
    assert client.get_user_session() is None


def test_login_with_browser_cookies_reports_a_signed_out_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """A browser without a NicoNico session gives an actionable error."""
    client = NicoNico()
    monkeypatch.setattr(NicoNico, "_load_browser_cookies", staticmethod(lambda _browser: [DummyCookie("nicosid", "1")]))

    with pytest.raises(LoginFailureError, match="Sign in"):
        client.login_with_browser_cookies()


def test_login_with_browser_cookies_skips_revoked_session_for_valid_later_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Automatic discovery validates candidates instead of stopping at a stale cookie."""
    client = NicoNico()
    attempted: list[str] = []

    def loader(browser: str) -> list[DummyCookie]:
        value = "stale" if browser == "chrome" else "valid"
        return [DummyCookie("user_session", value)]

    def login(_session: str) -> None:
        attempted.append(_session)
        if _session == "stale":
            raise LoginFailureError(message="revoked")

    monkeypatch.setattr(NicoNico, "_load_browser_cookies", staticmethod(loader))
    monkeypatch.setattr(client, "login_with_session", login)

    client.login_with_browser_cookies()

    assert attempted == ["stale", "valid"]


def test_login_with_browser_cookies_does_not_hide_transport_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Network failures during candidate validation are surfaced immediately."""
    client = NicoNico()
    monkeypatch.setattr(
        NicoNico,
        "_load_browser_cookies",
        staticmethod(lambda _browser: [DummyCookie("user_session", "candidate")]),
    )

    def fail_transport(_session: str) -> None:
        message = "validation timed out"
        raise requests.Timeout(message)

    monkeypatch.setattr(client, "login_with_session", fail_transport)

    with pytest.raises(requests.Timeout, match="validation timed out"):
        client.login_with_browser_cookies()


def test_login_with_browser_cookies_uses_the_imported_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """A found session cookie is handed to login_with_session."""
    client = NicoNico()
    monkeypatch.setattr(
        NicoNico,
        "_load_browser_cookies",
        staticmethod(lambda _browser: [DummyCookie("user_session", "user_session_sample")]),
    )
    used: list[str] = []
    monkeypatch.setattr(NicoNico, "login_with_session", lambda _self, session: used.append(session))

    client.login_with_browser_cookies("firefox")

    assert used == ["user_session_sample"]


def test_load_browser_cookies_rejects_an_unknown_browser() -> None:
    """An unsupported browser name is reported instead of silently ignored."""
    with pytest.raises(LoginFailureError, match="Unsupported browser"):
        NicoNico._load_browser_cookies("netscape")  # noqa: SLF001


def test_find_session_cookie_skips_unreadable_browsers(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unreadable cookie store must not hide a session another browser holds."""
    tried: list[str] = []

    def loader(browser: str) -> list[DummyCookie]:
        tried.append(browser)
        if browser != "firefox":
            msg = f"Could not read cookies from the browser: {browser} is locked"
            raise LoginFailureError(message=msg)
        return [DummyCookie("user_session", "user_session_sample")]

    monkeypatch.setattr(NicoNico, "_load_browser_cookies", staticmethod(loader))

    assert NicoNico._find_session_cookie(None) == "user_session_sample"  # noqa: SLF001
    assert tried[0] == "chrome"
    assert "firefox" in tried


def test_find_session_cookie_propagates_errors_for_a_named_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """Naming a browser explicitly surfaces why it could not be read."""

    def loader(browser: str) -> list[DummyCookie]:
        msg = f"Could not read cookies from the browser: {browser} is locked"
        raise LoginFailureError(message=msg)

    monkeypatch.setattr(NicoNico, "_load_browser_cookies", staticmethod(loader))

    with pytest.raises(LoginFailureError, match="is locked"):
        NicoNico._find_session_cookie("safari")  # noqa: SLF001
