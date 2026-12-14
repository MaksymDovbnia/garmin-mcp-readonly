# Security policy

## Reporting a vulnerability

Please report security issues **privately** using GitHub's private vulnerability reporting (the repository's **Security** tab → **Report a vulnerability**), not in a public issue.

Include what you found, how to reproduce it, and the version or commit you tested. **Never include real Garmin API keys, tokens, passwords or personal health data in a report** — redact them or use placeholder values.

## What counts as a vulnerability here

This project makes specific promises (see the README). A report is in scope if it shows that the server:

- accepts, logs, stores or transmits a Garmin password, or sends the Personal API key anywhere but Garmin's token service;
- sends data anywhere other than Garmin's Personal API host (`personal.connectapi.garmin.com`) and the MCP client that connected to it;
- can modify, upload or delete anything in a Garmin account (for example via `call_readonly`);
- leaks account or device identifiers, or GPS coordinates, in a way the scrubber is documented to prevent;
- writes token material to a place it should not (logs, error messages, the repository);
- in HTTP mode (`garmin-mcp-http`), lets a request without the configured bearer token reach a tool.

## Known limitations (not vulnerabilities)

These are documented in the README and are not treated as security bugs:

- The scrubber removes *known* identifier keys; raw-payload tools can carry keys it does not know.
- The key file and token cache are readable by anything running as your user.
- Garmin may throttle or change the Personal API; it publishes no request quota.

## Supported versions

Only the latest commit on the default branch is supported.
