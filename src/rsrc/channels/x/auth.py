"""Load the X search order and session cookies: process environment first, then a mode-600 env file.

Cookie values never appear in error messages.
"""

import json
import os
import re
import stat
from pathlib import Path

from rsrc import chrome


KEYS = ("AUTH_TOKEN", "CT0")
XQUIK_KEY = "XQUIK_API_KEY"
DEFAULT_PATH = Path("~/.config/rsrc/x.env")


class CookieError(Exception):
    code = "config"


def cookie_file(environ) -> Path:
    """Where the X credentials env file is looked for: $RSRC_X_ENV if set, else ~/.config/rsrc/x.env."""
    return Path(environ.get("RSRC_X_ENV") or DEFAULT_PATH).expanduser()


def load_cookies(environ=os.environ, path=None) -> tuple[str, str]:
    """Return (auth_token, ct0). Raises CookieError with a fix-it message."""
    path = Path(path).expanduser() if path else cookie_file(environ)
    values = {k: environ[k].strip() for k in KEYS if environ.get(k, "").strip()}
    if len(values) < len(KEYS) and path.exists():
        for key, value in _read_env_file(path).items():
            if key in KEYS and value:
                values.setdefault(key, value)
    missing = [k for k in KEYS if k not in values]
    if missing:
        raise CookieError(
            f"missing {', '.join(missing)}: set them in {path} (KEY=VALUE lines, chmod 600) "
            "or the environment; copy the auth_token and ct0 cookies from a logged-in x.com browser session"
        )
    for key, value in values.items():
        # Real values are hex. Anything else (newline, quote, separator) would be echoed by
        # urllib's invalid-header error, so reject it here naming only the key.
        if not re.fullmatch(r"[0-9A-Za-z]+", value):
            raise CookieError(f"{key} has unexpected characters; re-copy the cookie value")
    return values["AUTH_TOKEN"], values["CT0"]


def load_xquik_api_key(environ=os.environ, path=None) -> str:
    """Return XQUIK_API_KEY from the environment or the mode-600 env file. Never echoes the value."""
    path = Path(path).expanduser() if path else cookie_file(environ)
    value = environ.get(XQUIK_KEY, "").strip()
    if not value and path.exists():
        value = _read_env_file(path).get(XQUIK_KEY, "").strip()
    if not value:
        raise CookieError(
            f"missing {XQUIK_KEY}: set it in {path} (KEY=VALUE lines, chmod 600) "
            "or the environment; create an API key at https://dashboard.xquik.com/en/api-keys"
        )
    if not re.fullmatch(r"[0-9A-Za-z_-]+", value):
        raise CookieError(f"{XQUIK_KEY} has unexpected characters; re-copy the API key")
    return value


FX_BACKEND = "fxtwitter"
XQUIK_BACKEND = "xquik"
BACKENDS = (FX_BACKEND, XQUIK_BACKEND, "x-graphql", "x-browser", "x-chrome")


def chrome_settings_path(environ):
    return cookie_file(environ).with_name("x-chrome.json")


def chrome_settings(environ):
    try:
        doc = json.loads(chrome_settings_path(environ).read_text())
        if doc["backend"] == "x-chrome":
            for key in ("managed_endpoint", "endpoint"):
                if set(doc) == {"backend", key} and isinstance(doc[key], str):
                    chrome.address(doc[key], "http")
                    return doc[key], key == "managed_endpoint"
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, chrome.ChromeError):
        pass
    raise CookieError("Invalid Chrome connection settings. Run rsrc x connect again.")


def load_search_order(environ) -> tuple[str, ...]:
    """The backends a default `x search` tries, first to last: RSRC_X_SEARCH from the environment,
    else from the env file. With no order, use connected Chrome, XQUIK_API_KEY, a configured cookie
    pair, or FxTwitter. A blank value counts as unset, like a cookie.

    RSRC_X_FALLBACK (the setting this replaced) is an error rather than ignored: ignoring it would
    silently turn a fallback off.
    """
    path = cookie_file(environ)
    override = environ.get("RSRC_X_SEARCH", "").strip()
    if override == "x-chrome" or (not override and chrome_settings(environ)):
        return ("x-chrome",)
    settings = _read_env_file(path) if path.exists() else {}
    if environ.get("RSRC_X_FALLBACK", "").strip() or settings.get("RSRC_X_FALLBACK"):
        raise CookieError("RSRC_X_FALLBACK was replaced: remove it and set RSRC_X_SEARCH=fxtwitter,x-graphql "
                          f"(in {path} or the environment)")
    value = override or settings.get("RSRC_X_SEARCH", "").strip()
    if not value:
        if environ.get(XQUIK_KEY, "").strip() or settings.get(XQUIK_KEY):
            load_xquik_api_key(environ, path)
            return (XQUIK_BACKEND,)
        if any(environ.get(k, "").strip() or settings.get(k) for k in KEYS):
            load_cookies(environ, path)
            return ("x-graphql",)
        return (FX_BACKEND,)
    order = tuple(part.strip() for part in value.split(","))
    if "x-chrome" in order and len(order) > 1:
        raise CookieError("select x-chrome on its own to use Google Chrome")
    if "x-browser" in order and len(order) > 1:
        raise CookieError("select x-browser on its own to use your signed-in Ego Lite account")
    if any(backend not in BACKENDS for backend in order) or len(order) != len(set(order)):
        raise CookieError("RSRC_X_SEARCH accepts x-browser or x-chrome alone, or fxtwitter, xquik and x-graphql "
                          "in order, separated by commas with no duplicates or empty entries")
    return order


def _read_env_file(path: Path) -> dict[str, str]:
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise CookieError(f"{path} is accessible by other users; run: chmod 600 {path}")
    values = {}
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        # The decode error quotes the offending byte, so it is not passed on.
        raise CookieError(f"{path} could not be read as UTF-8 text; recreate it with KEY=VALUE lines") from None
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.removeprefix("export ").partition("=")
        if not sep or not key.strip():
            raise CookieError(f"{path} line {number}: expected KEY=VALUE")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values
