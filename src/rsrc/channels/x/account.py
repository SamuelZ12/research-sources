"""Browser commands read and update these deadlines under x-browser.lock."""

import json
import os
import tempfile
from math import ceil
from time import gmtime, strftime, time

RESERVE = 5
MAX_PAUSE = 3600


def load(path):
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(state, dict):
        return {}
    return {backend: entry for backend, entry in state.items()
            if isinstance(entry, dict) and type(entry.get("paused_until")) is int}


def deadline(path, backend):
    until = load(path).get(backend, {}).get("paused_until", 0)
    now = time()
    if now < until <= now + MAX_PAUSE:
        return until


def reset_time(data):
    rate = data.get("rate") or {}
    remaining, reset = rate.get("remaining"), rate.get("reset")
    now = int(time())
    limited = data.get("error") == "rate_limited"
    if not limited and (data.get("error") or type(remaining) is not int or remaining > RESERVE):
        return None
    if type(reset) is not int or reset <= now:
        if not limited:
            return None
        reset = now + 900
    return min(reset, now + MAX_PAUSE)


def save(path, backend, until):
    state = load(path)
    state[backend] = {"paused_until": until}
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as f:
        json.dump(state, f)
    os.replace(f.name, path)


def retry(until, reason):
    retry_at = strftime("%Y-%m-%dT%H:%M:%SZ", gmtime(until))
    minutes = ceil((until - time()) / 60)
    return retry_at, f"{reason} Run again after {retry_at} (about {minutes} min)."
