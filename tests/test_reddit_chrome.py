"""Replay Reddit DOM fixtures through the Chrome CLI and its real JS extraction."""
import json
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from rsrc import chrome, cli, proc
from rsrc.channels import reddit_chrome
from rsrc.channels.x import auth, connection

FIXTURES = Path(__file__).parent / "fixtures"
VM = Path(__file__).with_name("reddit_chrome_fixture.mjs")
ADDRESS = "http://127.0.0.1:9333"


def fixture(name):
    return json.loads((FIXTURES / f"reddit_{name}.json").read_text())


class FixtureChrome:
    def __init__(self, pages):
        self.pages = pages
        self.events = []

    def tab(self, endpoint):
        assert endpoint == ADDRESS
        browser = self

        class Tab:
            def __enter__(self):
                browser.events.append(("create",))
                return self

            def __exit__(self, *_):
                browser.events.append(("close", self.path))

            def start_navigation(self, url):
                self.url = url
                self.path = urlsplit(url).path
                self.frames = iter(browser.pages[self.path])
                self.frame = next(self.frames)
                browser.events.append(("navigate", self.path))

            def navigation_pending(self):
                return False

            def finish_navigation(self):
                pass

            def evaluate(self, expression):
                browser.events.append(("evaluate", self.path))
                result = subprocess.run(["node", str(VM)], check=True, text=True, capture_output=True,
                                        input=json.dumps({"expression": expression, "url": self.url, "frame": self.frame}))
                out = json.loads(result.stdout)
                if out["scrolled"]:
                    browser.events.append(("scroll", self.path))
                self.frame = next(self.frames, self.frame)
                return out["value"]

        return Tab()


@pytest.fixture
def session(capsys, monkeypatch, tmp_path):
    environ = {"PATH": str(tmp_path), "RSRC_X_ENV": str(tmp_path / "config/x.env")}
    monkeypatch.setattr(chrome, "discover", lambda url: chrome.address(url, "http"))

    def run(*argv, redirect=None, runner=None):
        ctx = cli.Context(environ=environ, redirect=redirect, runner=runner, sleep=lambda _: None)
        code = cli.main(list(argv), ctx)
        return code, json.loads(capsys.readouterr().out)

    def use(pages):
        replay = FixtureChrome(pages)
        monkeypatch.setattr(chrome, "OwnedTab", replay.tab)
        connection.save(environ, ADDRESS, False)
        return replay.events

    return environ, run, use


def test_shared_browser_connect_and_offline_check(session, monkeypatch):
    environ, run, _ = session
    code, out = run("browser", "connect", "--cdp", ADDRESS)
    assert code == 0 and out["items"][0]["text"] == (
        "Connected to Google Chrome. Sign in to Reddit or X in that Chrome window.")
    assert auth.load_search_order(environ) == ("x-chrome",)
    monkeypatch.setattr(chrome, "OwnedTab", lambda _: pytest.fail("check created a tab"))
    code, out = run("check", "reddit")
    assert code == 0
    assert out["items"][0]["raw"] == {"backend": "reddit-chrome"}
    assert out["items"][0]["text"] == "reddit-chrome: Chrome endpoint reachable (no Reddit request made)"
    assert auth.chrome_settings(environ) == (ADDRESS, False)
    code, _ = run("x", "connect", "--cdp", ADDRESS)
    assert code == 0 and auth.chrome_settings(environ) == (ADDRESS, False)


def test_managed_connect_opens_neutral_profile(session, monkeypatch):
    environ, run, _ = session
    calls = []
    monkeypatch.setattr(connection, "active", lambda _: calls and ADDRESS)
    monkeypatch.setattr(connection, "executable", lambda: "google-chrome")
    monkeypatch.setattr(connection.subprocess, "Popen", lambda argv, **kwargs: calls.append(argv))
    code, _ = run("browser", "connect")
    assert code == 0 and auth.chrome_settings(environ) == (ADDRESS, True)
    assert calls[0][-1] == "about:blank"
    assert str(connection.profile_path(environ).absolute()) in calls[0][1]


@pytest.mark.parametrize("state,message", [
    ("missing", reddit_chrome.MISSING), ("invalid", reddit_chrome.INVALID),
    ("unreachable", reddit_chrome.UNREACHABLE),
])
def test_unavailable_chrome_uses_same_error_on_check_and_read(session, monkeypatch, state, message):
    environ, run, _ = session
    if state != "missing":
        connection.save(environ, ADDRESS, False)
    if state == "invalid":
        auth.chrome_settings_path(environ).write_text("{}")
    if state == "unreachable":
        def unreachable(_):
            raise chrome.ChromeError(chrome.UNREACHABLE)
        monkeypatch.setattr(chrome, "discover", unreachable)
    for argv in (("check", "reddit"), ("reddit", "read", "1xootop"), ("reddit", "search", "Claude Code")):
        code, out = run(*argv)
        assert code == 2 and out["error"]["code"] == "config"
        if argv[0] == "check":
            assert out["items"][0]["text"] == message
            assert out["error"]["message"] == f"reddit: {message}"
        else:
            assert out["error"]["message"] == message


def test_ego_present_wins_and_explicit_chrome_overrides(session):
    environ, run, use = session
    (Path(environ["PATH"]) / "ego-browser").touch(mode=0o700)
    events = use({"/search/": [fixture("search")]})
    def ego(argv, _):
        assert argv[0] == "ego-browser"
        return proc.Result(0, "RSRC_REDDIT_OK\n", "")
    _, check = run("check", "reddit", runner=ego)
    assert check["items"][0]["raw"]["backend"] == "ego-browser"
    assert not events
    _, search = run("reddit", "search", "Claude Code", "--limit", "7", "--backend", "reddit-chrome")
    assert search["backend"] == "reddit-chrome" and len(search["items"]) == 7
    assert events[-1] == ("close", "/search/")


def test_read_share_follows_recorded_redirect_and_keeps_hydrated_item_fields(session):
    _, run, use = session
    thread = fixture("thread")
    early = {**thread, "comments": thread["comments"][:2]}
    path = "/comments/1xootop/"
    events = use({path: [early, thread]})
    def redirect(method, url, headers, _timeout):
        assert method == "GET" and url == "https://www.reddit.com/r/claude/s/example"
        assert not any(name.lower() == "cookie" for name in headers)
        return 301, thread["post"]["attrs"]["permalink"].encode()
    code, out = run("reddit", "read", "https://www.reddit.com/r/claude/s/example",
                    "--comments", "12", redirect=redirect)
    assert code == 0 and [a["backend"] for a in out["meta"]["attempts"]] == ["reddit-redirect", "reddit-chrome"]
    assert out["items"][0]["raw"] == thread["post"]
    assert [row["raw"] for row in out["items"][1:]] == thread["comments"]
    assert events == [("create",), ("navigate", path), ("evaluate", path), ("evaluate", path), ("close", path)]


@pytest.mark.parametrize("state,status,code", [
    ("missing", 404, "not_found"), ("private", 200, "blocked"),
    ("banned", 404, "blocked"), ("login", 200, "blocked"), ("removed", 200, None),
])
def test_thread_documents_classify_and_close(session, state, status, code):
    _, run, use = session
    frame = {**fixture("read_states")[state], "status": status}
    path = "/comments/ib3lzb/"
    events = use({path: [frame]})
    exit_code, out = run("reddit", "read", "ib3lzb")
    assert events[-1] == ("close", path)
    if code:
        assert exit_code == 1 and out["error"]["code"] == code and not out["items"]
    else:
        assert exit_code == 0 and out["meta"]["notes"] == [frame["post"]["removal_notice"]]


@pytest.mark.parametrize("initial", [True, False])
def test_challenge_never_scrolls_or_opens_comments_after_it(session, initial):
    _, run, use = session
    search = fixture("search")
    challenge = {"title": "Reddit - Prove your humanity", "status": 200, "captcha": True}
    frames = [challenge] if initial else [search, search, challenge]
    events = use({"/search/": frames})
    code, out = run("reddit", "search", "Claude Code", "--with-comments", "5")
    assert code == 1 and out["error"] == {"code": "blocked", "message": reddit_chrome.CHALLENGE}
    assert len(out["items"]) == (0 if initial else 7)
    assert events.count(("navigate", "/search/")) == 1
    assert events.count(("scroll", "/search/")) == (0 if initial else 1)
    assert events[-1] == ("close", "/search/")


@pytest.mark.parametrize("blocked", [False, True])
def test_search_previews_load_five_tabs_and_close_on_refusal(session, blocked):
    _, run, use = session
    search = fixture("search")
    posts = search["posts"][:5]
    pages = {"/search/": [search]}
    for index, post in enumerate(posts):
        frame = fixture("pinned_comments")
        post_id = post["context"]["post"]["id"]
        frame["post"]["attrs"] = {"id": post_id, "comment-count": "4"}
        for comment in frame["comments"]:
            comment["attrs"]["postid"] = post_id
            comment["attrs"]["permalink"] = post["href"] + comment["attrs"]["thingid"][3:] + "/"
        pages[post["href"]] = [frame]
        if index == 1 and blocked:
            pages[post["href"]] = [{"status": 429}]
    events = use(pages)
    code, out = run("reddit", "search", "Claude Code", "--with-comments", "5", "--limit", "5")
    assert code == int(blocked)
    kinds = [item["raw"]["kind"] for item in out["items"]]
    assert kinds == (["post", "comment", "comment", "comment"] + ["post"] * 4 if blocked else
                     ["post", "comment", "comment", "comment"] * 5)
    paths = [post["href"] for post in posts]
    # The search tab is closed. All five thread navigations are dispatched before
    # probing, and after the refusal the only remaining operations are closure.
    nav = [("navigate", path) for path in paths]
    offset = events.index(nav[0])
    assert events[offset:offset + 5] == nav
    assert events[-5:] == [("close", path) for path in reversed(paths)]
    if blocked:
        assert out["error"]["code"] == "rate_limited"
        assert [event for event in events[offset:] if event[0] == "evaluate"] == [
            ("evaluate", path) for path in paths[:2]]
    else:
        assert all("skipped 1 pinned comment" in note for note in out["meta"]["notes"])
