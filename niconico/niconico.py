"""A module to interact with the NicoNico API."""

from __future__ import annotations

import copy
import threading
import time
import warnings
from logging import Logger, getLogger
from typing import TYPE_CHECKING, cast

import requests

from niconico.channel import ChannelClient
from niconico.exceptions import LoginFailureError
from niconico.user import UserClient
from niconico.video import VideoClient

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = getLogger("niconico.py")

SESSION_COOKIE_NAME = "user_session"
COOKIE_DOMAIN = "nicovideo.jp"
SESSION_COOKIE_DOMAIN = f".{COOKIE_DOMAIN}"
DEFAULT_REQUEST_TIMEOUT = (10.0, 60.0)
SUPPORTED_BROWSERS = (
    "chrome",
    "firefox",
    "edge",
    "brave",
    "chromium",
    "opera",
    "vivaldi",
    "librewolf",
    "safari",
)


class NicoNico:
    """A class to interact with the NicoNico API."""

    logger: Logger
    session: requests.Session
    logined: bool
    premium: bool

    video: VideoClient
    user: UserClient
    channel: ChannelClient

    def __init__(self) -> None:
        """Initialize the class."""
        self.logger = logger
        self._session_lock = threading.RLock()
        self.session = requests.Session()
        self.logined = False
        self.premium = False
        self.video = VideoClient(self)
        self.user = UserClient(self)
        self.channel = ChannelClient(self)

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float | tuple[float, float] | None = DEFAULT_REQUEST_TIMEOUT,
    ) -> requests.Response:
        """Send a GET request to a URL.

        Args:
            url (str): The URL to send the request to.
            headers (dict[str, str] | None): Additional headers to send with the request.
            timeout: Connect and read timeout. Pass None to disable it.

        Returns:
            requests.Response: The response object.
        """
        req_headers = {
            "User-Agent": "niconico.py",
            "X-Frontend-Id": "6",
            "X-Frontend-Version": "0",
        }
        if headers is not None:
            req_headers.update(headers)
        with self._session_lock:
            return self.session.get(url, headers=req_headers, timeout=timeout)

    def post(
        self,
        url: str,
        *,
        data: dict[str, str] | str | bytes | None = None,
        json: object | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | tuple[float, float] | None = DEFAULT_REQUEST_TIMEOUT,
        allow_redirects: bool = True,
    ) -> requests.Response:
        """Send a POST request to a URL.

        Args:
            url (str): The URL to send the request to.
            data (dict[str, str] | str | bytes): The data to send with the request.
            json (object): The data to send with the request.
            headers (dict[str, str]): The headers to send with the request.
            timeout: Connect and read timeout. Pass None to disable it.
            allow_redirects: Whether to follow HTTP redirects.

        Returns:
            requests.Response: The response object.
        """
        req_headers = {
            "User-Agent": "niconico.py",
            "X-Frontend-Id": "6",
            "X-Frontend-Version": "0",
            "X-Niconico-Language": "ja-jp",
            "X-Client-Os-Type": "others",
            "X-Request-With": "https://www.nicovideo.jp",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": "https://www.nicovideo.jp",
            "Referer": "https://www.nicovideo.jp/",
        }
        if headers is not None:
            req_headers.update(headers)
        with self._session_lock:
            if json is None:
                return self.session.post(
                    url,
                    headers=req_headers,
                    data=data,
                    timeout=timeout,
                    allow_redirects=allow_redirects,
                )
            return self.session.post(
                url,
                headers=req_headers,
                json=json,
                timeout=timeout,
                allow_redirects=allow_redirects,
            )

    def put(
        self,
        url: str,
        *,
        data: dict[str, str] | str | bytes | None = None,
        json: object | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | tuple[float, float] | None = DEFAULT_REQUEST_TIMEOUT,
    ) -> requests.Response:
        """Send a PUT request to a URL.

        Args:
            url (str): The URL to send the request to.
            data (dict[str, str] | str | bytes): The data to send with the request.
            json (object): The JSON data to send with the request.
            headers (dict[str, str]): The headers to send with the request.
            timeout: Connect and read timeout. Pass None to disable it.

        Returns:
            requests.Response: The response object.
        """
        req_headers = {
            "User-Agent": "niconico.py",
            "X-Frontend-Id": "6",
            "X-Frontend-Version": "0",
            "X-Niconico-Language": "ja-jp",
            "X-Client-Os-Type": "others",
            "X-Request-With": "https://www.nicovideo.jp",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": "https://www.nicovideo.jp",
            "Referer": "https://www.nicovideo.jp/",
        }
        if headers is not None:
            req_headers.update(headers)
        with self._session_lock:
            if json is None:
                return self.session.put(url, headers=req_headers, data=data, timeout=timeout)
            return self.session.put(url, headers=req_headers, json=json, timeout=timeout)

    def delete(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float | tuple[float, float] | None = DEFAULT_REQUEST_TIMEOUT,
    ) -> requests.Response:
        """Send a DELETE request to a URL.

        Args:
            url (str): The URL to send the request to.
            headers (dict[str, str]): The headers to send with the request.
            timeout: Connect and read timeout. Pass None to disable it.

        Returns:
            requests.Response: The response object.
        """
        req_headers = {
            "User-Agent": "niconico.py",
            "X-Frontend-Id": "6",
            "X-Frontend-Version": "0",
            "X-Niconico-Language": "ja-jp",
            "X-Client-Os-Type": "others",
            "X-Request-With": "https://www.nicovideo.jp",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": "https://www.nicovideo.jp",
            "Referer": "https://www.nicovideo.jp/",
        }
        if headers is not None:
            req_headers.update(headers)
        with self._session_lock:
            return self.session.delete(url, headers=req_headers, timeout=timeout)

    def login_with_mail(self, mail: str, password: str, mfa: str | None = None) -> None:
        """Login to NicoNico with a mail and password.

        .. deprecated::
            NicoNico moved account authentication to a SPA protected by a bot
            challenge, and the endpoint this method posted to no longer exists.
            Use :meth:`login_with_browser_cookies` to reuse a browser you are already
            signed in with, or :meth:`login_with_session` if you already hold a token.

        Args:
            mail (str): The mail to login with.
            password (str): The password to login with.
            mfa (str | None): The MFA code to login with. Defaults to None.

        Raises:
            LoginFailureError: Always, because the endpoint was removed.
        """
        _ = mail, password, mfa
        message = (
            "login_with_mail is no longer supported: the login endpoint was removed and "
            "the login form is now protected by a bot challenge that has to be solved by a "
            "human. Use login_with_browser_cookies() to reuse a signed-in browser, or login_with_session() "
            "with a user_session token."
        )
        warnings.warn(message, DeprecationWarning, stacklevel=2)
        raise LoginFailureError(message=message)

    def login_with_browser_cookies(self, browser: str | None = None) -> None:
        """Login to NicoNico by importing the session cookie from a browser.

        Signing in through the website is the only supported way to authenticate,
        because the login form is protected by a bot challenge. This reads the
        ``user_session`` cookie held by a browser you are already signed in with.
        The library does not handle your username, password, or MFA response; the
        imported cookie is itself a sensitive bearer credential.

        Requires the optional ``browser`` extra::

            pip install "niconico.py[browser]"

        Args:
            browser (str | None): The browser to read the cookie from, for example
                ``"chrome"`` or ``"firefox"``. Every supported browser is tried when None.

        Raises:
            LoginFailureError: If the cookies could not be read, or no browser is
                signed in to NicoNico.
        """
        if browser is not None:
            session = self._find_session_cookie(browser)
            if session is not None:
                self.login_with_session(session)
                return
        else:
            for name in SUPPORTED_BROWSERS:
                try:
                    cookies = self._load_browser_cookies(name)
                except LoginFailureError as e:
                    logger.debug("Skipping %s: %s", name, e)
                    continue
                session = self._extract_session_cookie(cookies)
                if session is None:
                    continue
                try:
                    self.login_with_session(session)
                except LoginFailureError as e:
                    logger.debug("Skipping invalid NicoNico session from %s: %s", name, e)
                    continue
                return
        raise LoginFailureError(
            message=(
                "No valid NicoNico session was found in the browser. Sign in at "
                "https://www.nicovideo.jp/ first, then try again."
            ),
        )

    @staticmethod
    def _find_session_cookie(browser: str | None) -> str | None:
        """Look for the session cookie, trying every supported browser when none is named.

        Browsers that cannot be read are skipped: an unreadable cookie store, such as the
        one Safari keeps behind macOS privacy protection, must not hide a session another
        browser holds.
        """
        if browser is not None:
            return NicoNico._extract_session_cookie(NicoNico._load_browser_cookies(browser))
        for name in SUPPORTED_BROWSERS:
            try:
                cookies = NicoNico._load_browser_cookies(name)
            except LoginFailureError as e:
                logger.debug("Skipping %s: %s", name, e)
                continue
            session = NicoNico._extract_session_cookie(cookies)
            if session is not None:
                logger.debug("Using the NicoNico session held by %s.", name)
                return session
        return None

    @staticmethod
    def _load_browser_cookies(browser: str | None) -> Iterable[object]:
        """Read the NicoNico cookies a browser holds."""
        try:
            import browser_cookie3  # noqa: PLC0415
        except ImportError as e:  # pragma: no cover - depends on the optional extra
            raise LoginFailureError(
                message=(
                    "login_with_browser_cookies requires browser-cookie3. Install it with "
                    '`pip install "niconico.py[browser]"`.'
                ),
            ) from e
        loader = browser_cookie3.load if browser is None else getattr(browser_cookie3, browser, None)
        if loader is None or not callable(loader):
            raise LoginFailureError(message=f"Unsupported browser: {browser}")
        try:
            return cast("Iterable[object]", loader(domain_name=COOKIE_DOMAIN))
        except Exception as e:
            raise LoginFailureError(message=f"Could not read cookies from the browser: {e}") from e

    @staticmethod
    def _extract_session_cookie(cookies: Iterable[object]) -> str | None:
        """Pick a valid canonical NicoNico session cookie out of a browser jar."""
        candidates: list[tuple[float, str]] = []
        now = time.time()
        for cookie in cookies:
            value = getattr(cookie, "value", None)
            domain = str(getattr(cookie, "domain", "")).lower().lstrip(".")
            path = getattr(cookie, "path", None)
            secure = getattr(cookie, "secure", False)
            is_secure = secure is True or (isinstance(secure, int) and secure == 1)
            expires = getattr(cookie, "expires", None)
            if (
                getattr(cookie, "name", None) != SESSION_COOKIE_NAME
                or not value
                or domain != COOKIE_DOMAIN
                or path != "/"
                or not is_secure
            ):
                continue
            try:
                expiry = float("inf") if expires is None else float(expires)
            except (TypeError, ValueError):
                continue
            if expiry <= now:
                continue
            candidates.append((expiry, str(value)))
        if not candidates:
            return None
        return max(candidates, key=lambda candidate: (candidate[0], candidate[1]))[1]

    def _clear_session_cookies(self) -> None:
        """Remove every session cookie, including legacy domainless cookies."""
        with self._session_lock:
            for cookie in list(self.session.cookies):
                name = getattr(cookie, "name", None)
                if name == SESSION_COOKIE_NAME:
                    domain = getattr(cookie, "domain", None)
                    path = getattr(cookie, "path", None)
                    self.session.cookies.clear(domain, path, name)

    def login_with_session(self, session: str) -> None:
        """Login to NicoNico with a session.

        Args:
            session (str): The session to login with.
        """
        with self._session_lock:
            self._login_with_session_locked(session)

    def _login_with_session_locked(self, session: str) -> None:
        """Validate and install a session while holding the shared session lock."""
        self.logined = False
        self.premium = False
        self._clear_session_cookies()
        self.session.cookies.set(
            SESSION_COOKIE_NAME,
            session,
            domain=SESSION_COOKIE_DOMAIN,
            path="/",
            secure=True,
        )

        try:
            res = self.session.get("https://www.nicovideo.jp/", timeout=DEFAULT_REQUEST_TIMEOUT)
            res.raise_for_status()
        except requests.RequestException:
            self._clear_session_cookies()
            raise

        if res.url != "https://www.nicovideo.jp/":
            self._clear_session_cookies()
            raise LoginFailureError(message="Login failed")

        if res.headers.get("x-niconico-authflag") == "1":
            self.premium = False
        elif res.headers.get("x-niconico-authflag") == "3":
            self.premium = True
        else:
            self._clear_session_cookies()
            raise LoginFailureError(message="Login failed")

        self.logined = True

    def get_user_session(self) -> str | None:
        """Get the user session.

        Returns:
            str: The user session.
        """
        with self._session_lock:
            return self.session.cookies.get(
                SESSION_COOKIE_NAME,
                domain=SESSION_COOKIE_DOMAIN,
                path="/",
            )

    def logout(self) -> None:
        """Logout from NicoNico.

        Properly logs out by calling logout endpoint and clearing session data.
        Updates authentication state to reflect logged out status. If remote revocation
        fails, the request exception is propagated and local authentication is retained
        so the caller can retry or explicitly discard the client.
        """
        with self._session_lock:
            self._logout_locked()

    def _logout_locked(self) -> None:
        """Revoke authentication while holding the shared session lock."""
        if self.logined:
            original_session_cookies = [
                copy.copy(cookie)
                for cookie in self.session.cookies
                if getattr(cookie, "name", None) == SESSION_COOKIE_NAME
            ]
            try:
                response = self.session.get(
                    "https://account.nicovideo.jp/logout",
                    timeout=DEFAULT_REQUEST_TIMEOUT,
                )
                response.raise_for_status()
            except requests.RequestException:
                self._clear_session_cookies()
                for cookie in original_session_cookies:
                    self.session.cookies.set_cookie(cookie)
                raise
            self._clear_session_cookies()
            self.logined = False
            self.premium = False
            self.logger.debug("Logged out from NicoNico")
        else:
            self.logger.warning("Not logged in, cannot logout")
