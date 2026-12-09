"""Ego Lite setup advice worded for the system `rsrc` runs on: Ego Lite exists for macOS and Windows only."""

import sys

PLATFORM = sys.platform  # read through this name so tests can set the system
DOWNLOAD = "https://lite.ego.app"


def download_command() -> str | None:
    """The command that opens Ego Lite's download page on this system, or None where Ego Lite does not run."""
    opener = {"darwin": "open", "win32": "start"}.get(PLATFORM)  # `start` works in cmd.exe and PowerShell
    return f"{opener} {DOWNLOAD}" if opener else None


def system() -> str:
    """The name of a system Ego Lite does not run on, for "not available on ..."."""
    return "Linux" if PLATFORM.startswith("linux") else "this system"
