"""Advice for a missing ego-browser names only what the user's system can install: Ego Lite exists
for macOS and Windows, so Linux users are told it is unavailable and, for Reddit and X, pointed to Chrome."""
import json
from pathlib import Path

import pytest

from rsrc import cli, ego, proc
from rsrc.channels import check, x
from rsrc.channels.x import browser
from rsrc.channels.x.auth import CookieError

FIX = Path(__file__).parent / "fixtures"
INSTALL = {"darwin": "install Ego Lite (open https://lite.ego.app)",
           "win32": "install Ego Lite (start https://lite.ego.app)"}
SYSTEMS = ["darwin", "win32", "linux"]


@pytest.fixture
def system(request, monkeypatch):
    monkeypatch.setattr(ego, "PLATFORM", request.param)
    return request.param


def no_browser(argv, timeout, **limits):
    raise proc.Missing("ego-browser not found")


def message(capsys, argv, transport=None):
    code = cli.main(argv, cli.Context(environ={}, runner=no_browser, transport=transport, sleep=lambda s: None))
    out = json.loads(capsys.readouterr().out)
    assert code == 2 and out["error"]["code"] == "config"
    return out["error"]["message"]


def says_unavailable(text):
    return "Ego Lite" in text and "not available on Linux" in text


@pytest.mark.parametrize("system", SYSTEMS, indirect=True)
@pytest.mark.parametrize("argv", [["instagram", "read", check.INSTAGRAM_POST], ["check", "instagram"]])
def test_instagram(capsys, system, argv):
    page = (FIX / "instagram_post.html").read_bytes()
    text = message(capsys, argv, lambda *_: (200, page))
    if system == "linux":
        assert says_unavailable(text) and "install" not in text.lower()
    else:
        assert INSTALL[system].lower() in text.lower() and "Linux" not in text


@pytest.mark.parametrize("system", SYSTEMS, indirect=True)
@pytest.mark.parametrize("name", ["RedNote", "TikTok"])
@pytest.mark.parametrize("check", [False, True])
def test_login_channel(capsys, system, name, check):
    argv = ["check", name.lower()] if check else [name.lower(), "search", "claude code"]
    text = message(capsys, argv)
    if system == "linux":
        assert says_unavailable(text) and "install" not in text.lower()
    else:
        assert INSTALL[system] in text and f"sign in to {name}" in text


@pytest.mark.parametrize("system", SYSTEMS, indirect=True)
def test_reddit_search(capsys, monkeypatch, system):
    monkeypatch.setattr("rsrc.channels.reddit.which", lambda name: name if name == "ego-browser" else None)
    text = message(capsys, ["reddit", "search", "python"])
    assert "rsrc reddit connect" in text
    if system == "linux":
        assert says_unavailable(text) and "install" not in text.lower()
    else:
        assert INSTALL[system] in text


@pytest.mark.parametrize("system", SYSTEMS, indirect=True)
def test_check_reddit_live(capsys, system, tmp_path):
    cli.main(["check", "reddit", "--live-reddit"],
             cli.Context(environ={"XDG_CONFIG_HOME": str(tmp_path)}, runner=no_browser, sleep=lambda s: None))
    text = json.loads(capsys.readouterr().out)["error"]["message"]
    assert "rsrc reddit connect" in text
    assert says_unavailable(text) == (system == "linux")


@pytest.mark.parametrize("system", SYSTEMS, indirect=True)
def test_x_search_without_session(run_x, monkeypatch, system):
    monkeypatch.setattr(x.shutil, "which", lambda _: None)
    _, result, _ = run_x(["search", "q"], lambda *_: (503, b""))
    text = result["error"]["message"]
    assert "rsrc x connect" in text
    if system == "linux":
        assert says_unavailable(text) and "lite.ego.app" not in text
    else:
        assert text.endswith(("open " if system == "darwin" else "start ") + "https://lite.ego.app")


@pytest.mark.parametrize("system", SYSTEMS, indirect=True)
def test_x_browser_backend_without_ego(monkeypatch, system):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(CookieError) as error:
        browser.execute("unused")
    text = str(error.value)
    assert ("rsrc x connect" in text and says_unavailable(text)) if system == "linux" else "lite.ego.app" in text


@pytest.mark.parametrize("system", SYSTEMS, indirect=True)
def test_reddit_share_link_without_a_browser(capsys, monkeypatch, system, tmp_path):
    monkeypatch.setattr("rsrc.channels.reddit.which", lambda name: None)
    code = cli.main(["reddit", "read", "https://www.reddit.com/r/ModSupport/s/example"],
                    cli.Context(environ={"XDG_CONFIG_HOME": str(tmp_path)}, runner=no_browser))
    text = json.loads(capsys.readouterr().out)["error"]["message"]
    assert code == 2 and "rsrc reddit connect" in text
    assert ("Ego Lite" in text) == (system != "linux")
