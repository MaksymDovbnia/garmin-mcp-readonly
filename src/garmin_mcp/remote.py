"""Serve the same read-only tools over Streamable HTTP, for remote MCP clients.

This is what a Claude custom connector talks to. Every request must carry
``Authorization: Bearer <token>``, where the token is a long random secret read from
a file (``GARMIN_MCP_TOKEN_FILE``), so it never appears in a process listing, a
config file or the image. Anything without the right token gets a 401 and never
reaches a tool. ``/healthz`` answers without a token and returns no data.

By default the server listens on 127.0.0.1 only. In the Docker setup it listens
inside the container network and is reached through a Cloudflare Tunnel, so no
port is opened on the host.
"""

from __future__ import annotations

import hmac
import json
import os
import sys
from pathlib import Path
from typing import Any

from mcp.server.transport_security import TransportSecuritySettings

from .server import server

MIN_TOKEN_LENGTH = 32
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
MCP_PATH = "/mcp"
HEALTH_PATH = "/healthz"


class ConfigError(SystemExit):
    """Startup refused: the message says what to fix."""


def read_token(path_value: str) -> str:
    if not path_value:
        raise ConfigError(
            "GARMIN_MCP_TOKEN_FILE is not set. Point it at a file holding a random token of "
            f"at least {MIN_TOKEN_LENGTH} characters, e.g. made with `openssl rand -hex 32`."
        )
    path = Path(path_value).expanduser()
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(f"Cannot read GARMIN_MCP_TOKEN_FILE {path}: {type(exc).__name__}.") from None
    if len(token) < MIN_TOKEN_LENGTH or any(c.isspace() for c in token):
        raise ConfigError(
            f"The token in {path} must be at least {MIN_TOKEN_LENGTH} characters with no spaces."
        )
    return token


def _reply(status: int, body: dict[str, Any], extra: list[tuple[bytes, bytes]] | None = None):
    payload = json.dumps(body).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode())]
    return status, headers + (extra or []), payload


class BearerGate:
    """ASGI middleware: only requests with the right bearer token reach the MCP app."""

    def __init__(self, app: Any, token: str) -> None:
        self.app = app
        self._expected = f"Bearer {token}".encode()

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":  # lifespan events pass through
            await self.app(scope, receive, send)
            return
        if scope.get("path") == HEALTH_PATH and scope.get("method") in ("GET", "HEAD"):
            await self._send(send, *_reply(200, {"ok": True}))
            return
        supplied = dict(scope.get("headers") or []).get(b"authorization", b"")
        if not hmac.compare_digest(supplied, self._expected):
            await self._send(
                send, *_reply(401, {"error": "unauthorized"}, [(b"www-authenticate", b"Bearer")])
            )
            return
        await self.app(scope, receive, send)

    @staticmethod
    async def _send(send: Any, status: int, headers: list[tuple[bytes, bytes]], body: bytes) -> None:
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})


def allowed_hosts(raw: str, port: int) -> list[str]:
    """Host headers accepted (DNS-rebinding protection): the given names plus loopback."""
    hosts = [h.strip() for h in raw.split(",") if h.strip()]
    return hosts + [f"127.0.0.1:{port}", f"localhost:{port}"]


def build_app(token: str, hosts: list[str]) -> Any:
    app = server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,  # one user, no session affinity needed behind a tunnel
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=hosts
        ),
    )
    return BearerGate(app, token)


def main() -> None:
    token = read_token(os.environ.get("GARMIN_MCP_TOKEN_FILE", ""))
    host = os.environ.get("GARMIN_MCP_HOST", "") or DEFAULT_HOST
    port_raw = os.environ.get("GARMIN_MCP_PORT", "") or str(DEFAULT_PORT)
    if not port_raw.isdecimal():
        raise ConfigError(f"GARMIN_MCP_PORT must be a number, not {port_raw!r}.")
    port = int(port_raw)
    hosts = allowed_hosts(os.environ.get("GARMIN_MCP_ALLOWED_HOSTS", ""), port)

    import uvicorn  # imported here so the stdio server never loads an HTTP stack

    print(f"garmin-mcp: serving {MCP_PATH} on {host}:{port} for hosts {hosts}", file=sys.stderr)
    uvicorn.run(
        build_app(token, hosts),
        host=host,
        port=port,
        proxy_headers=False,
        server_header=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
