"""Tests for the HTTP transport: the bearer gate, startup checks and host checks. No network."""

import json

import pytest
from starlette.testclient import TestClient

from garmin_mcp import remote, server

TOKEN = "t" * 40
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
}
HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


@pytest.fixture
def client():
    app = remote.build_app(TOKEN, remote.allowed_hosts("garmin.example.com", 8000))
    with TestClient(app, base_url="http://garmin.example.com") as c:
        yield c


def post(client, body, token=TOKEN, **headers):
    auth = {"authorization": f"Bearer {token}"} if token is not None else {}
    return client.post("/mcp", content=json.dumps(body), headers={**HEADERS, **auth, **headers})


class TestBearerGate:
    @pytest.mark.parametrize("token", [None, "", "wrong", TOKEN + "x", TOKEN[:-1]])
    def test_requests_without_the_right_token_are_refused(self, client, token):
        response = post(client, INIT, token=token)
        assert response.status_code == 401
        assert response.json() == {"error": "unauthorized"}
        assert response.headers["www-authenticate"] == "Bearer"

    def test_the_token_must_be_a_bearer_token(self, client):
        response = client.post("/mcp", content=json.dumps(INIT), headers={**HEADERS, "authorization": TOKEN})
        assert response.status_code == 401

    def test_health_needs_no_token_and_returns_no_data(self, client):
        response = client.get("/healthz")
        assert response.status_code == 200 and response.json() == {"ok": True}

    def test_other_paths_need_the_token_too(self, client):
        assert client.get("/anything").status_code == 401

    def test_the_right_token_reaches_the_mcp_server(self, client):
        response = post(client, INIT)
        assert response.status_code == 200
        assert response.json()["result"]["serverInfo"]["name"] == "garmin"

    def test_tools_are_listed_over_http(self, client):
        response = post(client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, **{"mcp-protocol-version": "2025-06-18"})
        assert response.status_code == 200
        names = {t["name"] for t in response.json()["result"]["tools"]}
        assert names == {t.name for t in __import__("asyncio").run(server.server.list_tools())}

    def test_unknown_host_header_is_rejected(self):
        app = remote.build_app(TOKEN, remote.allowed_hosts("garmin.example.com", 8000))
        with TestClient(app, base_url="http://evil.example.com") as c:
            assert post(c, INIT).status_code in (400, 421)


class TestStartupChecks:
    def test_missing_token_file_setting_refuses_to_start(self):
        with pytest.raises(remote.ConfigError, match="GARMIN_MCP_TOKEN_FILE"):
            remote.read_token("")

    def test_unreadable_file_refuses_to_start(self, tmp_path):
        with pytest.raises(remote.ConfigError, match="Cannot read"):
            remote.read_token(str(tmp_path / "missing"))

    @pytest.mark.parametrize("value", ["short", "a" * 20 + " " + "b" * 20])
    def test_weak_tokens_refuse_to_start(self, tmp_path, value):
        (tmp_path / "t").write_text(value)
        with pytest.raises(remote.ConfigError, match="at least"):
            remote.read_token(str(tmp_path / "t"))

    def test_good_token_is_read_and_stripped(self, tmp_path):
        (tmp_path / "t").write_text(TOKEN + "\n")
        assert remote.read_token(str(tmp_path / "t")) == TOKEN

    def test_default_bind_is_loopback(self):
        assert remote.DEFAULT_HOST == "127.0.0.1"

    def test_allowed_hosts_always_include_loopback(self):
        assert remote.allowed_hosts(" a.example , b.example ", 9000) == [
            "a.example", "b.example", "127.0.0.1:9000", "localhost:9000",
        ]
