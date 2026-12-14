"""One-time setup that stores your Garmin Personal API key.

This is a terminal program the user runs themselves. The key is created on Garmin
Connect, pasted into a hidden prompt, checked against Garmin, and written to a file
readable only by you. It is never echoed, logged or put in the environment.
"""

from __future__ import annotations

import os
import sys
from getpass import getpass

from garmin_personal_api import PersonalApiAuthenticator

from .client import BASE_URL, KEY_PAGE, _brief, key_file, token_cache_file


def main() -> int:
    path = key_file()
    print("Store a Garmin Connect Personal API key for garmin-mcp.")
    print(f"Create a key at {KEY_PAGE} (it is shown only once).")
    print(f"It will be saved to {path}, readable only by you.\n")

    key = getpass("Personal API key (hidden): ").strip()
    if not key:
        print("No key entered.", file=sys.stderr)
        return 2

    authenticator = PersonalApiAuthenticator(bearer_token_cache_file=token_cache_file())
    authenticator.base_url = BASE_URL
    try:
        authenticator.obtain_token(key, force_refresh=True)
    except Exception as exc:  # noqa: BLE001 - this is the CLI's error boundary
        print(f"\nGarmin did not accept the key ({_brief(exc)}).", file=sys.stderr)
        return 1
    finally:
        authenticator.close()

    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(key + "\n")
    os.chmod(path, 0o600)  # O_CREAT's mode does not apply to an existing file
    del key

    print(f"\nSuccess. Key stored in {path}.")
    print(
        "The key expires on the date you chose when creating it; Garmin emails you "
        "about a week before. Then create a new key and run this again."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
