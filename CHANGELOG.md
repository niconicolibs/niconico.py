# Changelog

## 2.3.1 - 2026-12-06

### Security

- Scope `user_session` cookies to secure Niconico requests and validate cookies imported from browsers.
- Sanitize metadata-derived paths, refuse unsafe download URLs and protocols, and install downloads without overwriting existing paths or following destination symlinks.
- Require a TLS-hostname-verifying FFmpeg build (FFmpeg 8 or later, or a build using GnuTLS, libtls, Schannel, or SecureTransport), enable TLS verification, and bound stalled network I/O.
- Remove secrets and signed download data from debug output and child-process environments.
- Prevent token-bearing Watch API requests from following redirects.
- Validate and canonicalize Watch API targets before authenticated requests.
- Add HTTP timeouts, serialize shared HTTP session state, and provide robust FFmpeg timeout, cancellation, and child cleanup handling.
- Reject Windows script-based FFmpeg launchers that could be invoked through an implicit command shell.
- Reduce GitHub Actions permissions, isolate publishing credentials from builds, validate release tags, pin Actions to immutable revisions, and build only with the locked backend stack.

### Compatibility and migration

- Send the required `nvpcClientVersion=1` parameter, normalize the current `$watchV4` response, and merge its lazy user/channel, ranking, series, and waku metadata into the existing `WatchData` interface, with JSON-LD fallback when lazy metadata is unavailable.
- **CLI authentication:** `-s/--session TOKEN` has been removed because it exposes the token through process arguments and shell history. Use `--session-stdin` without a value (hidden prompt on a terminal, one line from piped stdin), or provide `NICONICO_USER_SESSION` from a secret store.
- **FFmpeg:** video downloads require FFmpeg 8 or later, or an older build using GnuTLS, libtls, Schannel, or SecureTransport. OpenSSL-based FFmpeg 4–7 lacks hostname verification, while mbedTLS builds cannot establish the required trust validation without an explicit CA file; both are rejected.
- **Logout:** a failed remote logout now raises the Requests exception and retains local authentication, allowing callers to retry revocation. A successful logout still clears local state.
- Custom output suffixes continue to select the FFmpeg container; secure staging now preserves the requested suffix.
- Custom output templates accept only plain `%(field)s` substitutions (plus `%%` for a literal percent); width, precision, and alternate conversion modifiers are rejected because they can recreate unsafe path components after sanitization.

### Dependencies

- Refresh compatible Python dependencies and development tools, including patched `certifi` and `urllib3` releases, and lock the Hatchling build backend and its transitive dependencies.
- Update and pin GitHub Actions used by CI, documentation, release, and PyPI publishing workflows.