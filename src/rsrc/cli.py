"""rsrc command line: exactly one JSON envelope on stdout, progress on stderr.

Each channel module exposes `register(subparsers)`, which adds its subcommands and
sets `run=<fn>` and `action=<name>` defaults. `run(args, ctx)` returns an envelope.
"""

import argparse
import json
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping

from rsrc import envelope as env
from rsrc import proc, update, views
from rsrc.channels import appstore, check, hn, instagram, linkedin, reddit, rednote, tiktok, x, youtube
from rsrc.entry import VERSION_FLAGS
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
    def __init__(self, **kwargs):
        super().__init__(allow_abbrev=False, formatter_class=argparse.RawDescriptionHelpFormatter, **kwargs)

    def children(self):
        return next((a.choices for a in self._actions if isinstance(a, argparse._SubParsersAction)), {})

    def error(self, message):
        raise UsageError(message)


def build_parser() -> Parser:
    parser = Parser(prog="rsrc", description="Read-only research sources. Prints one JSON envelope.")
    parser.add_argument(*VERSION_FLAGS, action="version", version=update.installed())
    channels = parser.add_subparsers(dest="channel", metavar="CHANNEL", required=True)
    for module in CHANNELS:
        module.register(channels)
    parser.epilog = 'Examples:\n  rsrc hn search "vibe coding" --brief\n  rsrc check hn appstore'
    for name, channel in channels.choices.items():
        children = channel.children()
        samples = []
        for action, command in (children or {name: channel}).items():
            if action != "connect":
                views.add_options(command)
            examples = EXAMPLES.get((name, action))
            if examples:
                lines = [f"  {command.prog} {args}".rstrip() for args in examples]
                command.epilog = "Examples:\n" + "\n".join(lines)
                if action != "connect":
                    samples.extend(lines if len(children) == 1 else lines[:1])
        if children and samples:
            channel.epilog = "Examples:\n" + "\n".join(samples[:2])
    return parser


EXAMPLES = {
    ("check", "check"): ("hn appstore", "x --live-x"),
    ("hn", "search"): ('"vibe coding" --brief', 'python --sort date --fields id,title,url'),
    ("hn", "read"): ("8863", "8863 --comments 10 --brief"),
    ("x", "search"): ('"vibe coding" --limit 10', '"from:karpathy" --top --brief'),
    ("x", "read"): ("20", "20 1886192184808149383 --brief"),
    ("x", "thread"): ("1886192184808149383", "1886192184808149383 --fields url,text"),
    ("x", "replies"): ("20 --limit 5", "20 --rank recency --brief"),
    ("x", "timeline"): ("karpathy", "karpathy --limit 5 --brief"),
    ("reddit", "search"): ("python --time week", "asyncio --subreddit Python --with-comments 2"),
    ("reddit", "top"): ("", "Python --time week --brief"),
    ("reddit", "read"): ("1641krf", "1641krf --comments 10 --brief"),
    ("youtube", "search"): ('"machine learning"', 'python --limit 5 --brief'),
    ("youtube", "read"): ("jNQXAC9IVRw", "jNQXAC9IVRw --words 100"),
    ("appstore", "search"): ("Wikipedia", '"Wikipedia" --country gb --brief'),
    ("appstore", "read"): ("324715238", "324715238 --country gb --sort helpful --limit 10"),
    ("tiktok", "search"): ("pottery", "pottery --limit 5 --brief"),
    ("tiktok", "read"): ('"<video-url>"', '"<video-url>" --comments 0 --words 500'),
    ("rednote", "search"): ("coffee", "coffee --sort latest --brief"),
    ("rednote", "read"): ('"<url-from-search>"', '"<url-from-search>" --comments 5'),
    ("instagram", "search"): ('"standing desk"', 'pottery --since 2026-01-01 --limit 5'),
    ("instagram", "read"): ('"<post-url>"', '"<reel-url>" --comments 0 --download ./media'),
    ("linkedin", "read"): ('"<post-url>"', '"<post-url>" --fields author,text'),
    ("linkedin", "profile"): ('"<profile-url>"', '"<profile-url>" --brief'),
    ("linkedin", "full"): ('"<profile-url>"', '"<profile-url>" --sections experience,education,posts'),
    ("x", "connect"): ("", "--cdp http://127.0.0.1:9222"),
    ("reddit", "connect"): ("", "--cdp http://127.0.0.1:9222"),
}


def home(parser):
    path = Path(sys.argv[0]).absolute()
    try:
        home_dir = Path.home()
    except RuntimeError:
        home_dir = None
    if home_dir and path.is_relative_to(home_dir):
        path = Path("~") / path.relative_to(home_dir)
    return {
        "bin": str(path), "description": parser.description, "version": update.installed(),
        "commands": {name: list(channel.children()) for name, channel in parser.children().items()},
        "on_path": {tool: bool(shutil.which(tool)) for tool in ("ego-browser", "yt-dlp", "deno", "vidscribe")},
        "help": ['rsrc hn search "<query>" --brief', "rsrc check <channel>"],
    }


def usage_hint(parser, channel, action):
    command = parser.children().get(channel, parser)
    if command is not parser:
        command = command.children().get(action, command)
    if choices := command.children():
        return f"{command.prog}: choose from {', '.join(choices)}"
    return " ".join(command.format_usage().split())


def print_envelope(envelope: dict) -> None:
    if warning := envelope.get("warning"):
        try:
            os.write(2, (warning + "\n").encode("utf-8", "backslashreplace"))
        except OSError:
            pass  # The JSON still carries the warning if the stderr reader closed its pipe.
    line = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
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
    parser = build_parser()
    if not argv:
        print_envelope(home(parser))
        return 0
    try:
        args = parser.parse_args(argv)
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
        if args.action != "connect":
            views.render(result, args)
    result["meta"]["returned"] = len(result["items"])
    if result["error"] and result["error"]["code"] == "usage":
        result["meta"]["help"] = [usage_hint(parser, result["channel"], result["action"])]
    elif note := update.note(ctx.environ, ctx.latest_release):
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
