"""Run a channel's page script in a disposable Ego Lite task space."""

import json
import os
import secrets
import time
from pathlib import Path

from rsrc import checks, ego, proc
from rsrc import envelope as env
from rsrc.channels.reddit import CLEANUP, output_tail, result_line

BACKEND = "ego-browser"
TIMEOUT = 120


def missing_browser(site):
    command = ego.download_command()
    if command:
        return f"ego-browser not found; install Ego Lite ({command}), keep it running and sign in to {site} in Ego Lite, then rerun"
    return f"ego-browser not found. {site} needs Ego Lite, which is not available on {ego.system()}"


def load(ctx, request: dict, site: str, pace_ms: int, *, script_name=None) -> tuple[dict | None, tuple[str, str] | None, dict]:
    """(page JSON, None, attempt) or (None, (code, message), attempt)."""
    script = Path(__file__).with_name(script_name or f"{site.lower()}_page.js")
    marker = f"RSRC_{site.upper()} "
    space = f"rsrc {site.lower()} {os.getpid()}-{secrets.token_hex(8)}"
    inputs = {**request, "space": space, "pace_ms": pace_ms, "block_markers": list(checks.BLOCK_MARKERS)}
    code = ego.script(inputs, script.read_text(encoding="utf-8"), ctx.environ)
    runner = ctx.runner or proc.run
    started = time.monotonic()
    try:
        result = runner(["ego-browser", "nodejs", "-e", code], TIMEOUT)
    except KeyboardInterrupt:
        _cleanup(runner, space, ctx.environ)
        raise
    except proc.Missing:
        return None, ("config", missing_browser(site)), \
            env.attempt(BACKEND, "config")
    except proc.Timeout:
        _cleanup(runner, space, ctx.environ)
        return None, ("timeout", f"ego-browser did not finish within {TIMEOUT} s"), \
            env.attempt(BACKEND, "timeout", ms=env.elapsed_ms(started))
    ms = env.elapsed_ms(started)
    if result.code:
        _cleanup(runner, space, ctx.environ)
    line = result_line(result, marker)
    try:
        page = json.loads(line[len(marker):]) if line is not None else None
    except ValueError:
        page = None
    if result.code or not isinstance(page, dict):
        tail = output_tail(result, marker)
        message = f"ego-browser exited with code {result.code}" if result.code else "ego-browser printed no result"
        return None, ("upstream_error", f"{message}: {tail}" if tail else message), \
            env.attempt(BACKEND, "upstream_error", ms=ms)
    return page, None, env.attempt(BACKEND, "ok", page.get("requests"), ms)


def _cleanup(runner, space: str, environ) -> None:
    try:
        code = ego.script({'space': space}, CLEANUP.read_text(encoding="utf-8"), environ)
        runner(["ego-browser", "nodejs", "-e", code], 15)
    except (proc.Missing, proc.Timeout, OSError):
        pass  # Best-effort cleanup; keep the original failure.
