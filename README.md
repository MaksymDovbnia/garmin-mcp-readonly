# garmin-mcp-readonly

**English** · [Українська](README.uk.md)

A small [MCP](https://modelcontextprotocol.io) server that lets an AI assistant **read** your own Garmin Connect training and health data: activities, sleep, HRV, Body Battery, stress, heart rate, SpO2, VO2 max, body composition, steps.

It reads through Garmin's official [Connect Personal API](https://developer.garmin.com/gc-developer-program/personal/personal-api) with a Personal API key you create yourself, so it never asks for or stores your password. It runs as a local process on your machine. It works with any MCP client that can launch a local stdio server — setup instructions below for **Claude Code, Claude Desktop, OpenAI Codex and Google Antigravity**.

> **Not affiliated with Garmin.** This project is not endorsed by Garmin. It uses Garmin's official Personal API through Garmin's own Python client, [`garmin-connect-personal-api-python`](https://github.com/garmin/connect-personal-api-python). The Personal API is for your own data and your own tools only: don't share your key or run this for other people. Garmin publishes no request quota and may throttle requests; see its [Personal API FAQ](https://developer.garmin.com/gc-developer-program/personal/personal-faq/).
>
> **Not available in the Personal API:** Training Readiness, Training Status and Training Load Balance. Earlier versions of this project read them through the unofficial `garminconnect` library; that support was removed.

## Contents

- [How it works](#how-it-works)
- [Install](#install)
- [Connect to your AI client](#connect-to-your-ai-client)
- [Run it on a server (Claude connector)](#run-it-on-a-server-claude-connector)
- [Tools](#tools)
- [Why read-only](#why-read-only)
- [Privacy and security](#privacy-and-security)
- [Configuration](#configuration)
- [Troubleshooting](#troubleshooting)
- [Development](#development)

## How it works

```
You: "How did my run go yesterday?"
   │
   ▼
Your AI client (MCP client) ──stdin/stdout, JSON-RPC──▶ garmin-mcp (local Python process)
                                                          │ server.py    picks the tool, parses dates, summarises
                                                          │ client.py    reads your Personal API key, renews a 24 h token
                                                          │ garmin_personal_api ──HTTPS GET──▶ personal.connectapi.garmin.com
                                                          │ privacy.py   strips identifiers and GPS
   ◀───────────────── compact result ─────────────────────┘
```

| File | Role |
|---|---|
| `src/garmin_mcp/auth.py` (`garmin-mcp-auth`) | One-time setup, run by you in a terminal. Takes your Personal API key in a hidden prompt, checks it with Garmin, and stores it in a file only you can read. |
| `src/garmin_mcp/client.py` | Reads the key file, exchanges the key for a 24-hour bearer token and renews it before it expires, makes requests one at a time (a call waits at most 30 s for its turn), and turns known Garmin errors into short hints. The Garmin host is pinned to `personal.connectapi.garmin.com`. |
| `src/garmin_mcp/server.py` | The MCP tools. Normalises dates (`today`, `yesterday`, `YYYY-MM-DD`) and reduces Garmin's ~100 fields per activity to the ~15 that answer real questions. |
| `src/garmin_mcp/privacy.py` | `scrub()` recursively removes known account/device identifier keys and GPS coordinates from every payload. |
| `tests/` | Unit tests, including tests that back the safety claims in this README. No network or credentials needed. |

The default transport is **stdio**: your AI client launches the process and talks to it over its standard input/output, and the server opens no network port. To reach it from the Claude apps instead, run `garmin-mcp-http` on a server; see [Run it on a server](#run-it-on-a-server-claude-connector).

## Install

Requires Python 3.12+.

```bash
git clone https://github.com/MaksymDovbnia/garmin-mcp-readonly.git
cd garmin-mcp-readonly
```

Install with [uv](https://docs.astral.sh/uv/) (recommended — it installs the exact dependency versions recorded in `uv.lock`):

```bash
uv sync --locked
```

or with plain pip (which resolves dependency versions itself):

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e .
```

Either way the executables end up in `.venv/bin/`. The repository is called `garmin-mcp-readonly`, but the commands it installs are `garmin-mcp` (the server) and `garmin-mcp-auth` (the one-time key setup).

Then create a Personal API key on [Garmin Connect → Settings → Personal API](https://connect.garmin.com/app/settings/personalApiToken) (choose how long it stays valid: 30, 90, 180 or 365 days; it is shown only once) and store it, **in your own terminal** (never through an AI assistant):

```bash
.venv/bin/garmin-mcp-auth
```

It asks for the key (hidden), checks it with Garmin and saves it to `~/.config/garmin/connect-personal-api-key` with mode `0600` (override with `GARMIN_PERSONAL_API_KEY_FILE`). That is the same file Garmin's own `gc-personal` CLI uses. The server exchanges the key for a bearer token that lasts 24 hours and renews it by itself; the token is cached in `~/.cache/garmin-mcp/`. Garmin emails you about a week before the key expires: then create a new key and run `garmin-mcp-auth` again.

> Pin what you run. Clone a specific tag or commit rather than tracking a moving branch, and review the roughly 950 lines in `src/` before you trust it with your Garmin key.

## Connect to your AI client

Every client needs the same two things:

- **`command`**: the **absolute** path to the `garmin-mcp` executable in your virtualenv — `/path/to/garmin-mcp-readonly/.venv/bin/garmin-mcp` below, where `/path/to/garmin-mcp-readonly` is wherever you cloned the repo. No arguments.
- **(optional) `GARMIN_PERSONAL_API_KEY_FILE`**: only if your key is not in the default `~/.config/garmin/connect-personal-api-key`.

Name the server `garmin`. After connecting, ask the assistant to "check my Garmin connection" (the `check_connection` tool) to confirm it works.

> **What has been tested.** The project is developed and used with Claude Code and Claude Desktop on macOS. The Codex and Antigravity sections follow each vendor's documentation and have **not** been run by the author; if something differs on your version, please open an issue.

### Claude Code

```bash
claude mcp add --scope user garmin -- /path/to/garmin-mcp-readonly/.venv/bin/garmin-mcp
```

`--scope user` makes it available in every project; drop it to register for the current project only. Check it:

```bash
claude mcp list
```

Inside a Claude Code session, `/mcp` shows the server and its status. With a custom key file, options go before the server name:

```bash
claude mcp add --scope user -e GARMIN_PERSONAL_API_KEY_FILE=/path/to/key-file garmin -- /path/to/garmin-mcp-readonly/.venv/bin/garmin-mcp
```

### Claude Desktop

Edit the config file (create it if it doesn't exist):

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "garmin": {
      "command": "/path/to/garmin-mcp-readonly/.venv/bin/garmin-mcp"
    }
  }
}
```

On Windows the executable is typically `.venv\Scripts\garmin-mcp.exe`. Fully quit and reopen Claude Desktop afterwards. For a custom key file add `"env": { "GARMIN_PERSONAL_API_KEY_FILE": "/path/to/key-file" }` next to `"command"`.

`manifest.json` is an experimental MCPB (Claude Desktop extension) descriptor. It passes the MCPB schema validator but has not been installed by the author, and it declares macOS only, the one platform the project has been exercised on. The config-file route above is the supported one.

### OpenAI Codex

The Codex CLI, the IDE extension and the ChatGPT desktop app share one configuration file, `~/.codex/config.toml`. Add the server with the CLI:

```bash
codex mcp add garmin -- /path/to/garmin-mcp-readonly/.venv/bin/garmin-mcp
codex mcp list
```

or edit `~/.codex/config.toml` directly:

```toml
[mcp_servers.garmin]
command = "/path/to/garmin-mcp-readonly/.venv/bin/garmin-mcp"
```

Notes:

- **Custom key file:** `codex mcp add garmin --env GARMIN_PERSONAL_API_KEY_FILE=/path/to/key-file -- /path/to/garmin-mcp-readonly/.venv/bin/garmin-mcp`, or add a `[mcp_servers.garmin.env]` table with `GARMIN_PERSONAL_API_KEY_FILE = "/path/to/key-file"`.
- **Use the global file.** A project-scoped `.codex/config.toml` only applies to trusted projects, and the path to your virtualenv is personal.
- **Status:** in the Codex TUI, `/mcp` lists the active MCP servers.
- **Approvals:** according to Codex's documentation, `default_tools_approval_mode = "writes"` (set inside `[mcp_servers.garmin]`) prompts only for tools that are not marked read-only. Every tool of this server is marked read-only, so that mode skips the prompts while still asking for anything else.
- **Timeouts:** Codex defaults to 10 s for startup and 60 s per tool call (`startup_timeout_sec`, `tool_timeout_sec`). The server starts in about a second and exchanges the key for a token on the first tool call, not at startup.

### Google Antigravity

In the agent panel open the `…` menu → **MCP Servers** → **Manage MCP Servers** → **View raw config**, and add the server to the `mcp_config.json` that opens:

```json
{
  "mcpServers": {
    "garmin": {
      "command": "/path/to/garmin-mcp-readonly/.venv/bin/garmin-mcp"
    }
  }
}
```

Notes:

- **Where the file lives:** Antigravity's documentation names `~/.gemini/config/mcp_config.json` (global, shared by the IDE and the CLI) and `.agents/mcp_config.json` (per workspace). Opening it from the UI avoids guessing the path for your version.
- **Plain JSON:** no comments, no trailing commas.
- **Environment variables:** you normally don't need any — the default key file is used. Antigravity's documentation doesn't describe `${VAR}` substitution in this file, and one user report says `env` values in the global config were not applied, so if you must set `GARMIN_PERSONAL_API_KEY_FILE`, write a literal absolute path.
- **Reload:** reload the server list from the MCP manager (`/mcp`) or restart Antigravity after editing.
- **Which model sees your data:** results from the tools go to whichever model Antigravity is using for that conversation (see [Privacy and security](#privacy-and-security)).

### Other MCP clients

Any client that can launch a local stdio MCP server works. Most accept the same shape as the Claude Desktop and Antigravity examples above: a server named `garmin` with `command` set to the absolute path of `garmin-mcp`, and optionally an `env` with `GARMIN_PERSONAL_API_KEY_FILE`.

### Try it

Ask your assistant things like:

- "Check my Garmin connection."
- "List my last 5 runs and compare their pace."
- "How did I sleep last night, and how is my HRV against baseline?"
- "How did my Body Battery and stress look this week?"
- "Plot my step counts for the last 30 days."

## Run it on a server (Claude connector)

To use the tools from the Claude apps (web, desktop, mobile, Cowork) or from agents without your computer running, host the server and add it to Claude as a **custom connector**. `garmin-mcp-http` serves the same tools over [Streamable HTTP](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports#streamable-http). Every request must carry `Authorization: Bearer <token>`, a random secret you make; anything else gets a 401 and never reaches a tool.

The setup in [`deploy/`](deploy/) runs it in Docker behind a [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/), so the server needs no open port and no certificate of its own: Cloudflare serves HTTPS on a hostname of a domain you already have there.

```
Claude (Anthropic's cloud) ──HTTPS + Bearer──▶ Cloudflare (garmin.example.com)
                                                 └─ tunnel ─▶ cloudflared ─▶ garmin-mcp:8000 (container, no host port)
                                                                              └─HTTPS GET─▶ personal.connectapi.garmin.com
```

### 1. Create the tunnel in Cloudflare

1. Cloudflare dashboard → **Zero Trust** → **Networks** → **Tunnels** → **Create a tunnel** → **Cloudflared**. Name it, e.g. `garmin-mcp`.
2. Copy the token from the install command shown (the long string after `--token`). You don't need to run that command.
3. **Public hostname**: subdomain `garmin` (or any name) on your domain, service type `HTTP`, URL `garmin-mcp:8000`.
4. If the domain uses **Cloudflare Access**, add an Access application for this hostname with a **Bypass** policy, or Claude's requests will hit the Access login page. The bearer token is what protects the server. Optionally add a WAF custom rule that blocks the hostname unless the source IP is in Anthropic's range `160.79.104.0/21` ([source](https://claude.com/docs/connectors/building/authentication#network-reference)) or your own IP (for Claude Code).

### 2. Start it on the server

Needs Docker with the Compose plugin.

```bash
git clone https://github.com/MaksymDovbnia/garmin-mcp-readonly.git
cd garmin-mcp-readonly/deploy
mkdir -p secrets && chmod 700 secrets
# The Personal API key (see Install). Typed into a hidden prompt, not your shell history:
read -rs KEY && (umask 077; printf '%s' "$KEY" > secrets/garmin_personal_api_key); unset KEY
# The connector's bearer token:
(umask 077; openssl rand -hex 32 > secrets/garmin_mcp_token)
# The container runs as uid 10001 and must be able to read both files:
sudo chown 10001:10001 secrets/*
cp .env.example .env && chmod 600 .env   # set GARMIN_MCP_HOSTNAME and CLOUDFLARE_TUNNEL_TOKEN
docker compose up -d --build
docker compose ps          # garmin-mcp should be "healthy", cloudflared "running"
```

Check it from anywhere (replace the hostname):

```bash
curl https://garmin.example.com/healthz                       # {"ok": true}
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://garmin.example.com/mcp   # 401
```

### 3. Add the connector in Claude

1. In Claude, open **Customize → Connectors**, click **+ Add**, then **Add custom connector**.
2. Name `Garmin`, URL `https://garmin.example.com/mcp`.
3. Under authentication choose **API key**, sent as **Authorization: Bearer**, and paste the contents of `secrets/garmin_mcp_token`.
4. Save, then in a chat enable it from **+ → Connectors** and ask "check my Garmin connection".

The connector is available in claude.ai, Claude Desktop, the mobile apps and Cowork. All tools are marked read-only. Claude's help page: [custom connectors](https://support.claude.com/en/articles/11175166-custom-connectors).

For **Claude Code**:

```bash
claude mcp add --scope user --transport http garmin https://garmin.example.com/mcp \
  --header "Authorization: Bearer $(cat secrets/garmin_mcp_token)"
```

### Operating it

- **Key expiry.** Garmin emails you about a week before the Personal API key expires. Create a new key, write it to `secrets/garmin_personal_api_key` as above, then `docker compose restart garmin-mcp`.
- **Rotate the bearer token** if it may have leaked: write a new one, restart, and update the connector in Claude.
- **Update.** `git pull && docker compose up -d --build`.
- **Logs.** `docker compose logs -f garmin-mcp` shows request lines and tool failures, never tokens or tool results.

### HTTP settings

| Variable | Default | Meaning |
|---|---|---|
| `GARMIN_MCP_TOKEN_FILE` | none (required) | File holding the bearer token, at least 32 characters. The server refuses to start without it. |
| `GARMIN_MCP_HOST` | `127.0.0.1` | Address to listen on. The Docker image sets `0.0.0.0` inside its own network. |
| `GARMIN_MCP_PORT` | `8000` | Port to listen on. |
| `GARMIN_MCP_ALLOWED_HOSTS` | none | Comma-separated `Host` header values to accept besides loopback, e.g. `garmin.example.com`. Requests for any other host are rejected (DNS-rebinding protection). |

## Tools

| Tool | Purpose |
|---|---|
| `check_connection` | Verify the key works; report unit system, time zone and token expiry |
| `list_activities` | Recent activities, newest first, optionally filtered by type |
| `list_activities_by_date` | Activities within a date range |
| `get_activity` | One activity, with optional splits and GPS; HR-zone minutes when Garmin has them |
| `daily_summary` | Steps, heart rate, stress, Body Battery, SpO2, respiration, sleep for a day |
| `get_sleep` | Sleep score, stages, SpO2, respiration and sleep stress |
| `get_hrv` | Overnight HRV against your baseline |
| `get_body_battery` | Body Battery per day: charged, drained, high, low, latest, feedback |
| `get_stress` | Daily stress levels over a range |
| `get_heart_rate` | Resting, min and max heart rate for a day, optional samples |
| `get_spo2` | Blood-oxygen summary for a day |
| `get_vo2_max` | Daily VO2 max estimates over a range |
| `get_body_composition` | Weight and composition over a range |
| `get_steps_range` | Daily step totals for trend questions |
| `call_readonly` | Escape hatch for any other `get_*` read of Garmin's official client (hydration, nutrition, fitness age, HR zones, …) |

Dates accept `YYYY-MM-DD`, `today` or `yesterday`. Ranges are limited to 366 days per call; Garmin caps some endpoints per request (steps and stress 28 days, sleep and Body Battery 31), and the tools fetch longer ranges in pieces.

Every tool answers with a single compact JSON document. An empty result is `[]`, `{}` or `null`, never an empty reply, so a client can always tell "no data" from a failure. A response over 100 KB is replaced by a short notice asking you to narrow the request.

## Why read-only

Reading is the whole scope of this project. It has no tools that upload, edit, log or delete anything, and pull requests that add write access are out of scope. That is a deliberate design choice:

- **Injected text can't change your account.** Activity names and other free-text fields from Garmin end up in the model's context. If one of them ever contains instructions, a server without write tools still cannot modify or delete your data.
- **Mistakes are cheap.** A wrong guess by the model can't corrupt your training history.
- **It stays auditable.** With no write paths, the code you need to review is small (roughly 950 lines), and you can check the read-only claim yourself (see [Verify it yourself](#verify-it-yourself)).

How it is enforced, beyond a label:

- A test runs every tool against a stand-in client that records each method the tools touch, and fails if any is not a `get_*` method.
- `call_readonly` rejects every method name that doesn't start with `get_`.
- A test fails if any read method of the installed Garmin client (following helper methods and functions, and flagging any use of the HTTP session that would hide a call, such as aliasing it) can reach the network through anything other than `session.get`, or reach a write request. A second test checks that the client's session is only ever used for `get`, a third that the only other request in the library is the key-for-token exchange, and a fourth that the audit covers every `get_*` method `call_readonly` can actually reach.
- A test also scans the tool code for write-style call names (`upload_…`, `delete_…`, `set_…`, and so on), which covers branches the behavioural test doesn't execute.
- Every tool is annotated with the MCP `readOnlyHint`, and a test fails if one isn't. That annotation is a hint to clients, not the protection itself — but clients can use it, for example Codex's `writes` approval mode (see [OpenAI Codex](#openai-codex)).

What read-only does **not** mean:

- **It doesn't make your data private.** What the tools read becomes part of your conversation with the assistant.
- **It doesn't stop leaks through other tools.** If the same session can also send email or browse the web, text injected into your data could try to use those. Be careful about which tools you combine.
- **It isn't zero writes.** Exchanging the key for a token is a POST to Garmin's token service, and the token is cached in a local file. Your account data is not changed.

If you need to upload workouts or log data, use a server built for that, for example [Taxuspt/garmin_mcp](https://github.com/Taxuspt/garmin_mcp), and review its tool list before enabling it.

## Privacy and security

### Where data goes

| Destination | What is sent | Why |
|---|---|---|
| Garmin (`*.garmin.com`) | Your Personal API key, exchanged for a 24-hour token, then authenticated GET requests | To fetch your own data |
| The AI client that launched the server, or that connects with the bearer token in HTTP mode | The tool results (summarised, scrubbed) | That is the purpose of an MCP server |
| Anywhere else | **Nothing** | The server has no telemetry, analytics or third-party endpoints |

Be precise about the second row: **whatever a tool returns becomes part of your conversation with the assistant**, and from there goes to the model provider behind that client — for example Anthropic, OpenAI or Google, depending on the client and the model you choose — under that provider's terms. This server cannot prevent that; it can only limit what it returns. If you don't want a piece of data in a conversation, don't ask a question that fetches it.

### What the server does and doesn't do

- **Runs locally over stdio by default.** No listening port. The optional HTTP mode (`garmin-mcp-http`) listens on loopback unless told otherwise, refuses to start without a bearer token of at least 32 characters, compares it in constant time, and checks the `Host` header.
- **Talks only to Garmin.** The project's own code imports no networking library. Garmin's client names a single host, `personal.connectapi.garmin.com`, and the server pins it even if `GARMIN_PERSONAL_API_BASE_URL` is set, so the key cannot be sent elsewhere.
- **Exports no telemetry.** The MCP SDK ships OpenTelemetry instrumentation that is on by default but does nothing unless an OpenTelemetry SDK/exporter is installed. None is (only `opentelemetry-api` is), and a test fails if one ever appears in the dependency tree.
- **Never handles your password.** The Personal API uses a key you create on Garmin Connect, which you can revoke there at any time. The key is read from a file, never from a tool argument or the environment, so it doesn't end up in client configs or transcripts.
- **Makes no write requests to your Garmin account.** The Personal API itself is read-only, `call_readonly` rejects any method not starting with `get_`, and in the pinned client every read method reaches the network only through `session.get` (see the audit below).
- **Declares every tool read-only.** All 15 tools carry the MCP `readOnlyHint`, and a test fails if a tool is registered without it, so clients can see up front that nothing here modifies data.
- **Turns known Garmin errors into short hints.** A rejected key, rate limits, too-long ranges, unreachable Garmin and not-found items come back as a one-line hint carrying only the HTTP status or exception type, never Garmin's response body or URL. A token revoked early is renewed and the call retried once. Other exceptions are not rewritten.
- **Caps response size.** A result over 100 KB comes back as a short notice with a preview, so a raw payload can't flood the model's context.
- **Summarises and scrubs responses.** Dedicated tools return a small set of chosen fields. Every payload is also passed through `scrub()`, which removes known identifier keys (profile IDs, display names, email, device IDs and serial numbers) and precise GPS. GPS can be turned back on per call with `include_location=True` on `get_activity`.
- **Keeps secrets out of git.** `.gitignore` excludes key and token files (`*personal-api-key*`, `*bearer-token*.json`, `tokens/`), so they are not picked up even if you point `GARMIN_PERSONAL_API_KEY_FILE` inside the repo. Still check `git status` before committing.

### Limitations — read these

- **The scrubber is a denylist.** It removes *known* keys. Tools that summarise (`list_activities`, `daily_summary`, `get_sleep`, `get_hrv`) return only fields chosen by the code, so they behave like an allowlist. Tools that return a scrubbed raw payload (`call_readonly`, `get_vo2_max`, `get_body_composition`, `get_steps_range`, `get_stress`, and the splits and samples add-ons of `get_activity` and `get_heart_rate`) can still contain an identifier Garmin adds under a key the scrubber doesn't know.
- **Some free-text and coarse-location fields pass through**: activity names you typed, the `locationName` (typically a city) on activities, and the last-used device *model* name.
- **Health data is sensitive by nature.** Sleep, heart rate and weight are personal even without an identifier attached.
- **The key file is a credential.** It holds your Personal API key in plain text (mode `0600`), and the token cache holds a 24-hour token. Anything running as your user can read them. Treat the key like a password, never commit or share it, and revoke it on Garmin Connect if it leaks.
- **No published quota.** Garmin may throttle or restrict Personal API requests without notice. Normal conversational use is a few dozen requests a day.
- **The read-only guarantee is tied to the pinned version.** `garmin-connect-personal-api-python` is pinned to an exact version in `pyproject.toml`, and the full dependency tree is recorded in `uv.lock` (install with `uv sync --locked`; plain `pip install` does not honour the lock file). A test in the suite fails if a read method in the installed client can reach the network through anything but `session.get`, so a dependency bump that breaks the guarantee is caught. If you bump it, also re-run the audit below.

### Verify it yourself

You shouldn't have to take any of this on trust. From the repo root, after installing:

**1. The project's own code contains no networking imports** (no output means none found):

```bash
grep -rnE "import (requests|httpx|urllib|socket|aiohttp)|from (requests|httpx|urllib)" src/
```

**2. Every host the Garmin library can contact:**

```bash
grep -rhoE 'https?://[a-zA-Z0-9./_{}-]+' \
  "$(.venv/bin/python -c 'import garmin_personal_api,os;print(os.path.dirname(garmin_personal_api.__file__))')" \
  --include='*.py' | sed -E 's#(https?://[^/]+).*#\1#' | sort -u
```

You should see only `https://personal.connectapi.garmin.com` (plus the Apache license URL in file headers).

**3. Every read method reaches the network only through a GET** — following helper methods and functions (needs the test extra, see [Development](#development)):

```bash
uv run --locked --extra test pytest tests/test_safety.py -q -k PersonalApiClient
```

**4. Watch it at runtime.** Use a network monitor (Little Snitch or LuLu on macOS, `ss`/`nethogs` on Linux) while asking your assistant a Garmin question, and confirm the only outbound connections from the server process go to `personal.connectapi.garmin.com`.

**5. Or run the whole safety suite.** `tests/test_safety.py` covers check 3 above, plus the `call_readonly` guard, a check that every tool is annotated read-only, only ever touches `get_*` client methods and names no write-style call, the rule that `GARMIN_PERSONAL_API_KEY_FILE` is the only environment variable the tools read (the HTTP mode adds only the settings listed under [HTTP settings](#http-settings)), the pinned Garmin host, and a check that no OpenTelemetry exporter is installed. See [Development](#development).

### Reporting a vulnerability

See [SECURITY.md](SECURITY.md).

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `GARMIN_PERSONAL_API_KEY_FILE` | `~/.config/garmin/connect-personal-api-key` | File holding your Personal API key. `${HOME}` references are expanded; an unresolved `${...}` placeholder from a client means "use the default". No other variable is ever expanded. |

There is intentionally no variable for the key itself, only for the file that holds it. To use several Garmin accounts, store one key file per account and register one server entry per account, each with its own name and `GARMIN_PERSONAL_API_KEY_FILE`.

## Troubleshooting

- **"No Garmin Personal API key found"** — create a key on Garmin Connect and run `garmin-mcp-auth` in a terminal.
- **"Garmin rejected the Personal API key"** — the key expired or was revoked; create a new one and run `garmin-mcp-auth` again.
- **"Garmin rejected the request (HTTP 400)"** — usually a date range over Garmin's per-request cap; the dedicated tools split ranges for you, `call_readonly` does not.
- **Server doesn't appear in Claude Desktop** — check the path in the config is absolute and points to the executable inside your virtualenv, then fully quit and reopen the app.
- **Server doesn't appear in Claude Code** — run `claude mcp list`; remove and re-add if the path is wrong (`claude mcp remove garmin`).
- **Server doesn't appear in Codex** — run `codex mcp list`, or `/mcp` in the TUI; check the `command` path in `~/.codex/config.toml` and that the TOML is valid.
- **Server doesn't appear in Antigravity** — check that `mcp_config.json` is valid JSON (no comments or trailing commas), then reload servers from the MCP manager or restart the app.
- **"Garmin rate limit hit"** — wait a few minutes, then retry.
- **"Another Garmin request is still running"** — requests to Garmin are made one at a time and a call waits at most 30 s for its turn; retry shortly.
- **A result with `"truncated": true`** — the response was over 100 KB and was replaced by a notice; ask for less (a shorter date range, or one activity).

## Development

```bash
uv sync --locked --extra test
uv run pytest tests/ -q
```

or, without uv:

```bash
.venv/bin/python -m pip install -e ".[test]"
.venv/bin/python -m pytest tests/ -q
```

Tests cover date parsing, the scrubber, activity summarising (including the nested single-activity payload), the error-hint wrapper, token renewal, key-file resolution, concurrency (one request at a time), range chunking, the one-JSON-block answer format, the response size cap, and the safety claims in this README (every tool read-only and touching only `get_*` methods, `call_readonly` guard, no networking imports in project code, only `GARMIN_PERSONAL_API_KEY_FILE` read from the environment, the pinned Garmin host, read methods reaching the network only through a GET). They need no network or credentials. CI runs them on every push and pull request.

## License

MIT
