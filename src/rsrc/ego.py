"""Ego Lite setup advice worded for the system `rsrc` runs on: Ego Lite exists for macOS and Windows only."""

import json
import os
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


PROFILE_ENV = "RSRC_EGO_PROFILE"


def prelude(environ=os.environ) -> str:
    """A script line that opens rsrc's new task spaces in the Ego Lite profile named by
    RSRC_EGO_PROFILE. Ego opens new spaces in its default profile, which may not be the one signed in
    to the site. Ego's `taskSpace(nameOrId, { profileId })` applies the profile to a new space only,
    so resuming a space by name or ID (search pages, cleanup) is unchanged."""
    profile = environ.get(PROFILE_ENV, "").strip()
    if not profile:
        return ""
    return ("const taskSpace = (nameOrId, options) => globalThis.taskSpace(nameOrId, "
            f"{{ profileId: {json.dumps(profile)}, ...options }});\n")


def script(inputs: dict, source: str, environ=os.environ) -> str:
    """A page script with its input as a JSON literal (never string-interpolated)."""
    return f"const INPUT = {json.dumps(inputs)};\n" + prelude(environ) + source
