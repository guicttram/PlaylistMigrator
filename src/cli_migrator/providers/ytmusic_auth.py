"""Builds browser.json from request headers copied from a logged-in browser."""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

from ytmusicapi import YTMusic, setup

# Headers that describe one particular request; with them YT Music answers HTTP 400.
# ytmusicapi adds some of them itself, so they are removed from its result.
_UNWANTED = {
    "accept-encoding", "alt-used", "connection", "content-encoding", "content-length",
    "content-type", "host", "priority", "te",
}
_REQUEST_LINE = re.compile(r"^\s*(GET|POST)\s+\S+\s+HTTP/\S+\s*$", re.M)


def build_headers(raw: str) -> dict[str, str]:
    """Headers for browser.json from the text pasted as it comes from DevTools."""
    text = _REQUEST_LINE.sub("", raw.replace("\r\n", "\n")).strip()
    headers = json.loads(setup(headers_raw=text))
    return {k: v for k, v in headers.items() if k.lower() not in _UNWANTED}


def check_login(auth_file: str) -> str:
    """Account name; raises if the session in the file is not logged in."""
    try:
        return YTMusic(auth_file).get_account_info()["accountName"]
    except Exception as e:  # logged out, the library fails while parsing the answer
        raise RuntimeError("YT Music did not accept these headers (are you logged in?)") from e


def write_auth_file(raw: str, path: str | Path, check=check_login) -> str:
    """Writes the file only if the login works, so a working one is never lost to a bad paste."""
    headers = build_headers(raw)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            json.dump(headers, f, indent=4, sort_keys=True)
        account = check(tmp)
        os.replace(tmp, target)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return account
