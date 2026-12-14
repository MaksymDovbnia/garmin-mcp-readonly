"""Garmin Connect Personal API session handling.

The server talks to Garmin only through Garmin's official Personal API client
(``garmin-connect-personal-api-python``). Authentication is a Personal API key that
the user creates on Garmin Connect and stores with ``garmin-mcp-auth``; the server
exchanges it for a short-lived bearer token and never sees a password.

The key is read from a file, never from an environment variable or a tool argument,
so it cannot end up in a client config file, a process listing or a transcript.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import date
from pathlib import Path
from typing import Any

from garmin_personal_api import (
    BearerToken,
    GarminPersonalApiClient,
    GarminPersonalApiError,
    HttpError,
    PersonalApiAuthenticator,
)
from garmin_personal_api.constants import DEFAULT_BASE_URL
from mcp.server.mcpserver.exceptions import ToolError

# Same default location as Garmin's own `gc-personal` CLI, so one key file serves both.
DEFAULT_KEY_FILE = "~/.config/garmin/connect-personal-api-key"
KEY_PAGE = "https://connect.garmin.com/app/settings/personalApiToken"

# Pinned on purpose. The library lets an environment variable change the host it sends
# the API key to; this project only ever talks to Garmin's production endpoint.
BASE_URL = DEFAULT_BASE_URL

# How long a call waits for its turn before giving up. Kept well under the 60 s tool
# timeout common in MCP clients, so a queued call fails with our message, not theirs.
_QUEUE_WAIT_S = 30.0

# Exchange the key for a new bearer token when the current one has less than this left.
_TOKEN_MARGIN_S = 15 * 60

_SETUP_HINT = (
    "No Garmin Personal API key found in {path}.\n"
    f"Create one at {KEY_PAGE}, then run `garmin-mcp-auth` in a terminal to store it."
)

_STATUS_HINTS: dict[int, tuple[str, str]] = {
    400: (
        "Garmin rejected the request",
        "Check the dates: some ranges are capped (steps and stress 28 days, sleep and "
        "Body Battery 31 days).",
    ),
    401: (
        "Garmin rejected the Personal API key",
        f"It may have expired or been revoked: create a new key at {KEY_PAGE} and run "
        "`garmin-mcp-auth`.",
    ),
    403: (
        "Garmin refused access",
        f"The Personal API key may have expired or been revoked: check {KEY_PAGE}.",
    ),
    404: ("Garmin has no such item", "Check the id or date."),
    429: ("Garmin rate limit hit", "Wait a few minutes, then retry."),
}


class AuthError(ToolError):
    """Raised when no usable API key is available.

    Subclasses ToolError so the setup hint reaches the caller intact instead of
    being flattened into a generic "unexpected exception".
    """


def key_file() -> Path:
    """File holding the Personal API key.

    ``${HOME}`` is expanded here because not every MCP client does it; no other
    ``${...}`` reference is ever expanded (a leading ``~`` is resolved by pathlib as
    usual). A value still containing ``${`` afterwards is an unresolved placeholder for
    an unset optional setting, so it means "use the default", not a literal path.
    """
    raw = os.environ.get("GARMIN_PERSONAL_API_KEY_FILE", "")
    if "${HOME}" in raw:  # only then is a home directory needed at all
        raw = raw.replace("${HOME}", str(Path.home()))
    if not raw or "${" in raw:
        raw = DEFAULT_KEY_FILE
    return Path(raw).expanduser()


def token_cache_file() -> Path:
    """Where the short-lived bearer token is cached between restarts (mode 0600)."""
    return Path("~/.cache/garmin-mcp/personal-api-bearer-token.json").expanduser()


def read_key(path: Path) -> str:
    try:
        key = path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        key = ""
    if not key:
        raise AuthError(_SETUP_HINT.format(path=path))
    return key


def _brief(exc: Exception) -> str:
    """Exception type plus a short message; an upstream body could quote token material."""
    return f"{type(exc).__name__}: {str(exc)[:160]}"


def _translate(exc: Exception) -> ToolError | None:
    """A short, actionable ToolError for a known failure, else None."""
    if isinstance(exc, HttpError):
        prefix, hint = _STATUS_HINTS.get(
            exc.status_code, ("Garmin request failed", "Retry later.")
        )
        if exc.status_code >= 500:
            prefix, hint = "Garmin is having trouble", "Retry in a few minutes."
        # Only the status code: the URL and body are not needed and the body is untrusted.
        return ToolError(f"{prefix} (HTTP {exc.status_code}). {hint}")
    if isinstance(exc, OSError):  # requests' ConnectionError and Timeout subclass OSError
        return ToolError(
            f"Garmin could not be reached ({type(exc).__name__}). "
            "Check the network or retry later."
        )
    if isinstance(exc, GarminPersonalApiError):
        return ToolError(f"Garmin Personal API error ({_brief(exc)}).")
    return None


class GarminReader(GarminPersonalApiClient):
    """The official client plus the two reads the tools need under a `get_*` name."""

    def get_activities(self, **filters: Any) -> Any:
        """Activity search; see ``search_activities`` for the filters."""
        return self.search_activities(**filters)

    def get_user_summary(self, calendar_date: str | date) -> Any:
        """One day's summary: steps, heart rate, stress, Body Battery, SpO2, respiration."""
        day = calendar_date.isoformat() if isinstance(calendar_date, date) else calendar_date
        return self.get("/usersummary-service/usersummary/daily", params={"calendarDate": day})


class _HintedClient:
    """Wraps the Personal API client: fresh token, one request at a time, short errors.

    * Before each call the bearer token is renewed if it expires within 15 minutes, and
      a call rejected with 401 is retried once with a newly exchanged token.
    * The SDK runs tools on worker threads and agentic clients call several at once, so
      requests are made one at a time. A call that cannot get its turn within
      ``queue_wait`` seconds fails with a clear message.
    * Known failures become a one-line ToolError carrying only the HTTP status or the
      exception type. Any other exception is re-raised untouched.
    """

    def __init__(
        self,
        client: Any,
        authenticator: Any,
        api_key: str,
        queue_wait: float = _QUEUE_WAIT_S,
        clock: Any = time.time,
    ) -> None:
        self._client = client
        self._auth = authenticator
        self._key = api_key
        self._token: BearerToken | None = None
        self._lock = threading.Lock()
        self._queue_wait = queue_wait
        self._clock = clock

    def _refresh(self, force: bool = False) -> None:
        if not force and self._token and self._token.expires_at - self._clock() > _TOKEN_MARGIN_S:
            return
        self._token = self._auth.obtain_token(self._key, force_refresh=force)
        self._client.update_bearer_token(self._token.access_token)

    def get_token_expiry(self) -> float | None:
        """Expiry of the current bearer token, seconds since the epoch."""
        return self._token.expires_at if self._token else None

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._client, name)  # AttributeError for unknown names is kept
        if not callable(attr):
            return attr

        def call(*args: Any, **kwargs: Any) -> Any:
            if not self._lock.acquire(timeout=self._queue_wait):
                raise ToolError(
                    f"Another Garmin request is still running (waited {self._queue_wait:g}s "
                    "for its turn). Retry shortly."
                )
            try:
                self._refresh()
                try:
                    return attr(*args, **kwargs)
                except HttpError as exc:
                    if exc.status_code != 401:
                        raise
                    self._refresh(force=True)  # the token was revoked early; try once more
                    return attr(*args, **kwargs)
            except Exception as exc:
                if (hint := _translate(exc)) is not None:
                    raise hint from None
                raise
            finally:
                self._lock.release()

        return call


_client: _HintedClient | None = None
_connect_lock = threading.Lock()


def connect() -> _HintedClient:
    """Return a client for the Personal API, reusing it across tool calls."""
    global _client
    with _connect_lock:
        if _client is not None:
            return _client

        api_key = read_key(key_file())
        authenticator = PersonalApiAuthenticator(bearer_token_cache_file=token_cache_file())
        authenticator.base_url = BASE_URL
        reader = GarminReader("")  # the real token is set before the first request
        reader.base_url = BASE_URL
        _client = _HintedClient(reader, authenticator, api_key)
        return _client


def reset() -> None:
    """Drop the cached client so the next call re-reads the key file."""
    global _client
    with _connect_lock:
        _client = None
