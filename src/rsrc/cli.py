"""rsrc command line: exactly one JSON envelope on stdout, progress on stderr.

Each channel module exposes `register(subparsers)`, which adds its subcommands and
sets `run=<fn>` and `action=<name>` defaults. `run(args, ctx)` returns an envelope.
"""

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, Mapping

from rsrc import envelope as env
from rsrc import proc, update
from rsrc.channels import appstore, check, hn, instagram, linkedin, reddit, rednote, tiktok, x, youtube
from rsrc.http import redirect_transport, urllib_transport

CHANNELS: list = [x, reddit, hn, linkedin, instagram, tiktok, rednote, youtube, appstore, check]
FIXED_ACTIONS = {"check": "check"}  # channels without an action word


@dataclass
class Context:
    """Everything a channel may touch outside the process; injected in tests."""
    environ: Mapping[str, str] = field(default_factory=lambda: os.environ)
    transport: Callable = urllib_transport
    redirect: Callable = redirect_transport  # same signature; answers (status, Location) unfollowed
    runner: Callable = proc.run
    sleep: Callable = time.sleep
    latest_release: Callable | None = None  # returns PyPI's newest version; None means no update check


class UsageError(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def build_parser() -> Parser:
    parser = Parser(prog="rsrc", description="Read-only research sources. Prints one JSON envelope.")
    parser.add_argument("--version", action="version", version=f"rsrc {update.installed()}")
    channels = parser.add_subparsers(dest="channel", metavar="CHANNEL", required=True)
    for module in CHANNELS:
        module.register(channels)
    return parser


def print_envelope(envelope: dict) -> None:
    if warning := envelope.get("warning"):
        try:
            os.write(2, (warning + "\n").encode("utf-8", "backslashreplace"))
        except OSError:
            pass  # The JSON still carries the warning if the stderr reader closed its pipe.
    line = json.dumps(envelope, ensure_ascii=False)
    # Valid JSON, but str.splitlines() and some readers treat these as line breaks.
    for char in ("\u2028", "\u2029", "\u0085"):
        line = line.replace(char, f"\\u{ord(char):04x}")
    # A lone surrogate from upstream JSON cannot be encoded as UTF-8; its \udXXX escape is valid JSON.
    line = line.encode("utf-8", "backslashreplace").decode("utf-8")
    # print() encodes with the locale's codec (cp1252 on Windows), which cannot hold most text.
    if sys.stdout.encoding and sys.stdout.encoding.lower().replace("-", "") != "utf8" and hasattr(sys.stdout, "buffer"):
        sys.stdout.flush()
        sys.stdout.buffer.write(line.encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()
        return
    print(line, flush=True)


def main(argv=None, ctx: Context | None = None) -> int:
    ctx = ctx or Context(latest_release=update.pypi_latest)
    argv = sys.argv[1:] if argv is None else argv
    try:
        args = build_parser().parse_args(argv)
    except UsageError as e:
        channel = _word(argv, 0)
        action = FIXED_ACTIONS[channel] if channel in FIXED_ACTIONS else _word(argv, 1)
        result = env.usage(channel, action, str(e))
    except SystemExit as e:  # --help
        return e.code
    else:
        try:
            result = args.run(args, ctx)
        except Exception as e:  # type only: str(e) could carry secrets
            result = env.envelope(args.channel, args.action, None, None,
                                  error=env.error("upstream_error", f"internal error: {type(e).__name__}"))
    if note := update.note(ctx.environ, ctx.latest_release):
        result["meta"]["notes"] = [*result["meta"]["notes"], note]
    print_envelope(result)
    return env.exit_code(result)


def _word(argv, index):
    """The channel (index 0) or action (index 1) a failed parse was aimed at, or None.

    Positionals come first (`rsrc CHANNEL ACTION ...`); option values are never guessed at."""
    words = list(argv[:2])
    if index >= len(words) or any(w.startswith("-") for w in words[:index + 1]):
        return None
    return words[index]


if __name__ == "__main__":
    sys.exit(main())
