"""Says when PyPI has a newer rsrc than the one running.

One request a day at most, with the answer cached. A check that fails says nothing:
it must never change a command's result or exit code."""

import http.client
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

from rsrc.entry import PACKAGE, installed
from rsrc.http import HttpError, urllib_transport

URL = f"https://pypi.org/pypi/{PACKAGE}/json"
OPT_OUT = "RSRC_NO_UPDATE_CHECK"
CHECK_EVERY_S = 24 * 60 * 60
TIMEOUT_S = 2
# The file an installer leaves at the top of the environment it made, and how that installer updates.
INSTALLERS = (
    ("uv-receipt.toml", f"To update, run: uv tool upgrade {PACKAGE}"),
    ("pipx_metadata.json", f"To update, run: pipx upgrade {PACKAGE}"),
)
UVX_CACHE = "archive-v0"  # uvx runs from an environment in this folder of uv's cache
UVX = f"To use it, run rsrc as: uvx {PACKAGE}@latest"
PIP = ("-m", "pip", "install", "--upgrade", PACKAGE)  # run with this Python: a bare `pip` may be another one's
FETCH_ERRORS = (OSError, http.client.HTTPException, HttpError, ValueError, LookupError, TypeError)


def pypi_latest() -> str:
    headers = {"Accept": "application/json", "User-Agent": f"rsrc/{installed()}"}
    status, body = urllib_transport("GET", URL, headers, None, timeout=TIMEOUT_S)
    if status != 200:
        raise HttpError(f"PyPI answered HTTP {status}")
    return json.loads(body)["info"]["version"]


def cache_path(environ) -> Path:
    return Path(environ.get("XDG_CACHE_HOME") or "~/.cache").expanduser() / "rsrc" / "update.json"


def how_to_update(prefix: str = sys.prefix, python: str = sys.executable) -> str:
    root = Path(prefix)
    for receipt, how in INSTALLERS:
        if (root / receipt).is_file():
            return how
    if UVX_CACHE in root.parts:
        return UVX
    join = subprocess.list2cmdline if os.name == "nt" else shlex.join
    return f"To update, run: {join([python, *PIP])}"


def note(environ, latest_release, **options) -> str | None:
    """The line for `meta.notes` when a newer release exists, else None.

    `latest_release()` returns PyPI's newest version and is called only when the cached answer is
    over a day old. A failed call keeps the last known version and is not retried for a day."""
    if latest_release is None or environ.get(OPT_OUT):
        return None
    try:
        return _note(environ, latest_release, **options)
    except Exception:  # the command's result is already computed, and nothing here may cost the caller it
        return None


def _note(environ, latest_release, *, version=None, now=time.time, prefix=sys.prefix) -> str | None:
    version = version or installed()
    current = _release(version)
    if current is None:
        return None
    path = cache_path(environ)
    cached = _read(path)
    latest = cached.get("latest")
    checked_at = cached.get("checked_at")
    moment = now()
    if not isinstance(checked_at, (int, float)) or not moment - CHECK_EVERY_S < checked_at <= moment:
        try:
            latest = latest_release()
        except FETCH_ERRORS:
            pass
        _write(path, {"checked_at": moment, "latest": latest})
    newest = _release(latest)
    if newest is None or newest <= current:
        return None
    return f"rsrc {latest} is out and this is {version}. {how_to_update(prefix)}"


def _release(version) -> tuple[int, ...] | None:
    """A plain release such as 1.2.3 as numbers, so that 1.2 equals 1.2.0; None for anything else,
    which is never compared."""
    if not isinstance(version, str):
        return None
    parts = version.split(".")
    if not all(part.isascii() and part.isdigit() for part in parts):
        return None
    numbers = [int(part) for part in parts]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    return tuple(numbers)


def _read(path: Path) -> dict:
    try:
        cached = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return cached if isinstance(cached, dict) else {}


def _write(path: Path, cached: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cached) + "\n", encoding="utf-8")
    except OSError:
        pass  # A home that cannot be written to means a check on every run, each at most TIMEOUT_S.
