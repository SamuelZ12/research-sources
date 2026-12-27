"""Browser commands read and update these deadlines under x-browser.lock.

X budgets search and timeline apart (seen 2026-12-27), so each backend and command has its own.
"""

import json
import tempfile
from math import ceil
from pathlib import Path
from time import gmtime, strftime, time

RESERVE = 5
MAX_PAUSE = 3600
COMMANDS = ("search", "timeline")
WAIT_HINT = " Or run now with --wait and a command timeout over an hour."


def load(path):
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(state, dict):
        return {}
    return {key: entry for key, entry in state.items()
            if isinstance(entry, dict) and type(entry.get("paused_until")) is int}


def deadline(path, backend, command):
    until = load(path).get(f"{backend} {command}", {}).get("paused_until", 0)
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
        reset = now + 900
    return min(reset, now + MAX_PAUSE)


def save(path, backend, commands, until):
    state = load(path)
    for command in commands:
        running = deadline(path, backend, command) or 0
        state[f"{backend} {command}"] = {"paused_until": max(until, running)}
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        temp = Path(directory) / path.name
        temp.write_text(json.dumps(state), encoding="utf-8")
        temp.replace(path)


def retry_at(until):
    return strftime("%Y-%m-%dT%H:%M:%SZ", gmtime(until))


def retry(until, reason):
    minutes = ceil((until - time()) / 60)
    return retry_at(until), f"{reason} Run again after {retry_at(until)} (about {minutes} min)."
