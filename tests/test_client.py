"""Tests for the Personal API wrapper: key file, token renewal, errors, queueing. No network."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import requests
from garmin_personal_api import BearerToken, HttpError
from mcp.server.mcpserver.exceptions import ToolError

from garmin_mcp import client as client_module
from garmin_mcp.client import DEFAULT_KEY_FILE, AuthError, _HintedClient, key_file, read_key


class FakeAuth:
    def __init__(self, lifetime=24 * 3600, now=1_000_000.0):
        self.calls = []
        self.lifetime = lifetime
        self.now = now

    def obtain_token(self, key, force_refresh=False):
        self.calls.append((key, force_refresh))
        return BearerToken(access_token=f"tok{len(self.calls)}", expires_at=self.now + self.lifetime)


class FakeClient:
    measurement = "metric"

    def __init__(self):
        self.tokens = []
        self.exc = None

    def update_bearer_token(self, token):
        self.tokens.append(token)

    def get_ok(self, a, b=0):
        return {"sum": a + b, "token": self.tokens[-1]}

    def get_raises(self):
        raise self.exc


def hinted(exc=None, auth=None, clock=lambda: 1_000_000.0):
    client = FakeClient()
    client.exc = exc
    return _HintedClient(client, auth or FakeAuth(), "KEY", clock=clock)


def http(status, body=""):
    return HttpError(status_code=status, method="GET", url="https://x/y", response_text=body)


class TestPassthrough:
    def test_forwards_args_kwargs_and_return_value(self):
        assert hinted().get_ok(1, b=2)["sum"] == 3

    def test_non_callable_attributes_pass_through(self):
        assert hinted().measurement == "metric"

    def test_unknown_attribute_still_raises_attribute_error(self):
        # call_readonly relies on getattr(..., None) returning None for these.
        assert getattr(hinted(), "get_nothing", None) is None

    def test_unrecognised_exceptions_are_re_raised_untouched(self):
        original = ValueError("boom")
        with pytest.raises(ValueError) as info:
            hinted(original).get_raises()
        assert info.value is original


class TestTokenRenewal:
    def test_token_is_exchanged_once_and_reused(self):
        auth = FakeAuth()
        shared = hinted(auth=auth)
        assert shared.get_ok(1)["token"] == "tok1"
        assert shared.get_ok(1)["token"] == "tok1"
        assert auth.calls == [("KEY", False)]

    def test_token_close_to_expiry_is_renewed(self):
        auth = FakeAuth(lifetime=10 * 60)  # inside the 15-minute margin
        shared = hinted(auth=auth)
        shared.get_ok(1)
        shared.get_ok(1)
        assert len(auth.calls) == 2

    def test_a_401_forces_a_new_token_and_retries_once(self):
        auth = FakeAuth()
        client = FakeClient()
        attempts = []

        def flaky():
            attempts.append(client.tokens[-1])
            if len(attempts) == 1:
                raise http(401)
            return "ok"

        client.get_flaky = flaky
        shared = _HintedClient(client, auth, "KEY", clock=lambda: 1_000_000.0)
        assert shared.get_flaky() == "ok"
        assert attempts == ["tok1", "tok2"]
        assert auth.calls[-1] == ("KEY", True)

    def test_a_second_401_reports_the_key(self):
        with pytest.raises(ToolError, match="Personal API key"):
            hinted(http(401)).get_raises()

    def test_expiry_is_reported(self):
        shared = hinted()
        assert shared.get_token_expiry() is None
        shared.get_ok(1)
        assert shared.get_token_expiry() == 1_000_000.0 + 24 * 3600


class TestErrorTranslation:
    @pytest.mark.parametrize(
        "exc, expected",
        [
            (http(400), "28 days"),
            (http(403), "revoked"),
            (http(404), "no such item"),
            (http(429), "rate limit"),
            (http(503), "trouble"),
            (requests.ConnectionError("dns"), "could not be reached"),
            (requests.Timeout("slow"), "could not be reached"),
        ],
    )
    def test_known_errors_become_tool_errors_with_a_hint(self, exc, expected):
        with pytest.raises(ToolError) as info:
            hinted(exc).get_raises()
        assert expected.lower() in str(info.value).lower()

    def test_response_body_and_url_are_never_forwarded(self):
        with pytest.raises(ToolError) as info:
            hinted(http(429, "SECRET" + "x" * 500)).get_raises()
        text = str(info.value)
        assert "SECRET" not in text and "https://x" not in text and len(text) < 200
        assert info.value.__cause__ is None and info.value.__suppress_context__

    def test_a_rejected_key_during_the_exchange_is_explained(self):
        class Rejecting(FakeAuth):
            def obtain_token(self, key, force_refresh=False):
                raise HttpError(status_code=401, method="POST", url="u", response_text="")

        with pytest.raises(ToolError, match="garmin-mcp-auth"):
            hinted(auth=Rejecting()).get_ok(1)


class TestKeyFile:
    DEFAULT = Path(DEFAULT_KEY_FILE).expanduser()
    VAR = "GARMIN_PERSONAL_API_KEY_FILE"

    def test_default_when_unset(self, monkeypatch):
        monkeypatch.delenv(self.VAR, raising=False)
        assert key_file() == self.DEFAULT

    def test_default_when_empty(self, monkeypatch):
        monkeypatch.setenv(self.VAR, "")
        assert key_file() == self.DEFAULT

    def test_explicit_path_is_used(self, monkeypatch, tmp_path):
        monkeypatch.setenv(self.VAR, str(tmp_path / "key"))
        assert key_file() == tmp_path / "key"

    def test_home_reference_is_expanded(self, monkeypatch, tmp_path):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv(self.VAR, "${HOME}/key")
        assert key_file() == tmp_path / "key"

    def test_unresolved_client_placeholder_means_default(self, monkeypatch):
        # Some MCP clients pass the literal placeholder when an optional setting is blank.
        monkeypatch.setenv(self.VAR, "${user_config.key_file}")
        assert key_file() == self.DEFAULT

    def test_only_home_is_expanded_never_other_variables(self, monkeypatch):
        monkeypatch.setenv("SOME_SECRET", "hunter2")
        monkeypatch.setenv(self.VAR, "${SOME_SECRET}/key")
        assert key_file() == self.DEFAULT

    def test_key_is_read_and_stripped(self, tmp_path):
        (tmp_path / "key").write_text("  abc123\n")
        assert read_key(tmp_path / "key") == "abc123"

    @pytest.mark.parametrize("content", [None, "", "   \n"])
    def test_missing_or_empty_key_gives_setup_hint(self, tmp_path, content):
        path = tmp_path / "key"
        if content is not None:
            path.write_text(content)
        with pytest.raises(AuthError, match="garmin-mcp-auth"):
            read_key(path)


class TestQueueing:
    def test_a_call_that_cannot_get_its_turn_fails_clearly(self):
        release = threading.Event()
        holding = threading.Event()
        client = FakeClient()

        def block():
            holding.set()
            release.wait(5)

        client.get_block = block
        client.get_quick = lambda: 1
        shared = _HintedClient(client, FakeAuth(), "KEY", queue_wait=0.05, clock=lambda: 1_000_000.0)
        holder = threading.Thread(target=shared.get_block)
        holder.start()
        assert holding.wait(2), "the holder never started"
        try:
            with pytest.raises(ToolError, match="still running"):
                shared.get_quick()
        finally:
            release.set()
            holder.join()
        assert shared.get_quick() == 1

    def test_the_turn_is_released_after_an_error(self):
        shared = hinted(http(429))
        with pytest.raises(ToolError):
            shared.get_raises()
        assert shared.get_ok(1)["sum"] == 1

    def test_garmin_requests_are_made_one_at_a_time(self):
        state = {"active": 0, "max": 0}
        guard = threading.Lock()
        client = FakeClient()

        def slow():
            with guard:
                state["active"] += 1
                state["max"] = max(state["max"], state["active"])
            time.sleep(0.03)
            with guard:
                state["active"] -= 1

        client.get_slow = slow
        shared = _HintedClient(client, FakeAuth(), "KEY", clock=lambda: 1_000_000.0)
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda _: shared.get_slow(), range(6)))
        assert state["max"] == 1


class TestConnect:
    @pytest.fixture(autouse=True)
    def _isolated(self, monkeypatch, tmp_path):
        (tmp_path / "key").write_text("abc")
        monkeypatch.setenv("GARMIN_PERSONAL_API_KEY_FILE", str(tmp_path / "key"))
        client_module.reset()
        yield
        client_module.reset()

    def test_simultaneous_first_calls_share_one_client(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            clients = list(pool.map(lambda _: client_module.connect(), range(8)))
        assert all(c is clients[0] for c in clients)

    def test_missing_key_raises_setup_hint(self, monkeypatch, tmp_path):
        monkeypatch.setenv("GARMIN_PERSONAL_API_KEY_FILE", str(tmp_path / "nope"))
        with pytest.raises(AuthError):
            client_module.connect()
