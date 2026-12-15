import json
import os
import subprocess
import sys
import types

import pytest

from rsrc import cli, update
from rsrc import envelope as env
from rsrc.http import HttpError

DAY = 24 * 60 * 60


class Releases:
    """Stands in for PyPI: answers with `latest`, or raises it, and counts the requests."""

    def __init__(self, latest):
        self.latest = latest
        self.requests = 0

    def __call__(self):
        self.requests += 1
        if isinstance(self.latest, Exception):
            raise self.latest
        return self.latest


@pytest.fixture
def environ(tmp_path):
    return {"XDG_CACHE_HOME": str(tmp_path)}


def note(environ, releases, *, version="1.2.0", at=0.0, prefix="/usr"):
    return update.note(environ, releases, version=version, now=lambda: at, prefix=prefix)


def test_a_newer_release_is_named_with_the_command_that_installs_it(environ, tmp_path):
    prefix = tmp_path / "tools" / "research-sources"
    prefix.mkdir(parents=True)
    (prefix / "uv-receipt.toml").write_text("", encoding="utf-8")
    assert note(environ, Releases("1.10.0"), prefix=str(prefix)) == (
        "rsrc 1.10.0 is out and this is 1.2.0. To update, run: uv tool upgrade research-sources")


@pytest.mark.parametrize("latest", ["1.2.0", "1.2", "1.2.0.0", "1.1.9", "0.9"])
def test_nothing_is_said_when_this_version_is_current(environ, latest):
    assert note(environ, Releases(latest)) is None


@pytest.mark.parametrize("version,latest", [("1.2.0", "2.0.0rc1"), ("1.2.0.dev1", "2.0.0"), ("unknown", "2.0.0"),
                                            ("1.2.0", None), ("1.2.0", "")])
def test_a_version_that_is_not_a_plain_release_is_never_compared(environ, version, latest):
    assert note(environ, Releases(latest), version=version) is None


def test_pypi_is_asked_once_a_day(environ):
    releases = Releases("1.3.0")
    assert note(environ, releases, at=1000.0)
    assert note(environ, releases, at=1000.0 + DAY - 1)
    assert releases.requests == 1
    releases.latest = "1.4.0"
    assert "rsrc 1.4.0" in note(environ, releases, at=1000.0 + DAY)
    assert releases.requests == 2


def test_a_clock_that_went_backwards_asks_again(environ):
    releases = Releases("1.3.0")
    note(environ, releases, at=5000.0)
    note(environ, releases, at=4000.0)
    assert releases.requests == 2


@pytest.mark.parametrize("failure", [OSError("no route"), HttpError("PyPI answered HTTP 503"),
                                     ValueError("not JSON"), KeyError("info")])
def test_a_failed_check_says_nothing_and_waits_a_day(environ, failure):
    releases = Releases(failure)
    assert note(environ, releases, at=0.0) is None
    assert note(environ, releases, at=DAY - 1) is None
    assert releases.requests == 1


def test_a_failed_check_keeps_the_last_known_release(environ):
    releases = Releases("1.3.0")
    note(environ, releases, at=0.0)
    releases.latest = OSError("no route")
    assert "rsrc 1.3.0" in note(environ, releases, at=float(DAY))


def test_an_unreadable_cache_is_checked_again(environ, tmp_path):
    path = update.cache_path(environ)
    path.parent.mkdir(parents=True)
    path.write_text("[not what was written", encoding="utf-8")
    assert "rsrc 1.3.0" in note(environ, Releases("1.3.0"))
    assert json.loads(path.read_text(encoding="utf-8"))["latest"] == "1.3.0"


def test_a_cache_folder_that_cannot_be_made_still_reports(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    assert "rsrc 1.3.0" in note({"XDG_CACHE_HOME": str(blocker)}, Releases("1.3.0"))


def test_opting_out_makes_no_request(environ):
    releases = Releases("9.0.0")
    assert note({**environ, update.OPT_OUT: "1"}, releases) is None
    assert releases.requests == 0
    assert not update.cache_path(environ).exists()


@pytest.mark.parametrize("folders,receipt,expected", [
    (("anywhere", "research-sources"), "uv-receipt.toml", "To update, run: uv tool upgrade research-sources"),
    (("venvs", "research-sources"), "pipx_metadata.json", "To update, run: pipx upgrade research-sources"),
    (("uv", "archive-v0", "708ZAb4MK"), None, "To use it, run rsrc as: uvx research-sources@latest"),
    (("project", ".venv"), None, "To update, run: python3 -m pip install --upgrade research-sources"),
])
def test_the_update_advice_matches_how_rsrc_was_installed(tmp_path, folders, receipt, expected):
    prefix = tmp_path.joinpath(*folders)
    prefix.mkdir(parents=True)
    if receipt:
        (prefix / receipt).write_text("", encoding="utf-8")
    assert update.how_to_update(str(prefix), "python3") == expected


def test_pip_advice_quotes_the_running_python(tmp_path):
    python = str(tmp_path / "my venv" / "python")
    advice = update.how_to_update(str(tmp_path), python)
    quoted = f'"{python}"' if os.name == "nt" else f"'{python}'"
    assert advice == f"To update, run: {quoted} -m pip install --upgrade research-sources"


@pytest.mark.parametrize("checked_at", ["1" + "0" * 400, "-1e999", '"yesterday"', "null"])
def test_a_cache_with_a_nonsense_time_is_checked_again(environ, checked_at):
    path = update.cache_path(environ)
    path.parent.mkdir(parents=True)
    path.write_text('{"checked_at": %s, "latest": "1.2.0"}' % checked_at, encoding="utf-8")
    assert "rsrc 1.3.0" in note(environ, Releases("1.3.0"), at=1000.0)


def test_a_machine_with_no_home_folder_gets_no_note(monkeypatch):
    def no_home(self):
        raise RuntimeError("Could not determine home directory.")
    monkeypatch.setattr(update.Path, "expanduser", no_home)
    releases = Releases("1.3.0")
    assert note({}, releases) is None


def _transport(status, body):
    def transport(method, url, headers, body_, *, timeout):
        assert (method, url) == ("GET", "https://pypi.org/pypi/research-sources/json")
        assert timeout <= 2
        return status, body
    return transport


def test_pypi_latest_reads_the_newest_version(monkeypatch):
    monkeypatch.setattr(update, "urllib_transport", _transport(200, b'{"info": {"version": "1.3.0"}}'))
    assert update.pypi_latest() == "1.3.0"


def test_pypi_latest_fails_on_an_error_status(monkeypatch):
    monkeypatch.setattr(update, "urllib_transport", _transport(503, b"<html>"))
    with pytest.raises(HttpError):
        update.pypi_latest()


@pytest.fixture
def fake_channel(monkeypatch):
    def register(subparsers):
        for name, items in (("found", [env.item(id="1")]), ("empty", [])):
            run = lambda args, ctx, items=items: env.envelope("fake", "read", None, "fake", items,
                                                               meta={"notes": ["from the source"]})
            subparsers.add_parser(name).set_defaults(run=run, action="read")
    monkeypatch.setattr(cli, "CHANNELS", [types.SimpleNamespace(register=register)])


def _printed(capsys):
    out, err = capsys.readouterr()
    assert err == ""
    return json.loads(out)


@pytest.mark.parametrize("command,code", [("found", 0), ("empty", 66)])
def test_the_cli_adds_the_note_after_the_sources_notes(fake_channel, capsys, environ, monkeypatch, command, code):
    monkeypatch.setattr(update, "installed", lambda: "1.2.0")
    ctx = cli.Context(environ=environ, latest_release=Releases("1.3.0"))
    assert cli.main([command], ctx) == code
    notes = _printed(capsys)["meta"]["notes"]
    assert notes[0] == "from the source"
    assert notes[1].startswith("rsrc 1.3.0 is out and this is 1.2.0. To ")


def test_a_failed_check_leaves_the_result_as_it_was(fake_channel, capsys, environ, monkeypatch):
    monkeypatch.setattr(update, "installed", lambda: "1.2.0")
    assert cli.main(["found"], cli.Context(environ=environ, latest_release=Releases(OSError("no route")))) == 0
    assert _printed(capsys)["meta"]["notes"] == ["from the source"]


def test_the_installed_command_checks_pypi(fake_channel, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.delenv(update.OPT_OUT, raising=False)
    monkeypatch.setattr(update, "installed", lambda: "1.2.0")
    monkeypatch.setattr(update, "pypi_latest", lambda: "1.3.0")
    assert cli.main(["found"]) == 0
    assert "rsrc 1.3.0" in _printed(capsys)["meta"]["notes"][1]


def test_version_flag_prints_the_installed_version(capsys):
    assert cli.main(["--version"], cli.Context(environ={})) == 0
    assert capsys.readouterr().out == f"{update.installed()}\n"


@pytest.mark.parametrize("flag", ["-v", "-V", "--version"])
def test_version_does_not_load_sources(flag):
    script = """import sys
from rsrc.entry import main
assert main() == 0
assert 'rsrc.cli' not in sys.modules
"""
    result = subprocess.run([sys.executable, "-c", script, flag], capture_output=True, text=True, check=True)
    assert result.stdout == f"{update.installed()}\n" and result.stderr == ""
