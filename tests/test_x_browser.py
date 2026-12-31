import json
import subprocess
from pathlib import Path

import pytest

from rsrc import cli, ego
from rsrc.channels.x import account, browser, search
from rsrc.http import Client

FIXTURES = Path(__file__).parent / "fixtures"
def session_result(monkeypatch, payload):
    scripts = []
    def execute(script, timeout=None):
        scripts.append(script)
        return ["RSRC_X " + json.dumps(payload)]
    monkeypatch.setattr(browser, "execute", execute)
    return scripts


def test_recorded_browser_page(monkeypatch):
    doc = json.loads((FIXTURES / "x_graphql_latest.json").read_text(encoding="utf-8"))
    timeline = doc["data"]["search_by_raw_query"]["search_timeline"]["timeline"]
    tweets = [entry["content"]["itemContent"]["tweet_results"]["result"]
              for instruction in timeline["instructions"] for entry in instruction.get("entries", [])
              if "tweet_results" in entry["content"].get("itemContent", {})]
    scripts = session_result(monkeypatch, {"tweets": tweets, "cursor": None})
    with browser.Searcher(Client(min_interval=1, max_requests=2), {}) as session:
        rows, cursor = session.page("q", "Latest", None, 20)
    assert rows == [r | {"source": "x-browser"} for r in search.parse_page(doc)[0]]
    assert cursor is None and session.client.requests_made == 2
    assert len(scripts) == 2 and "task.finish" in scripts[-1]


@pytest.mark.parametrize(("code", "dispatched"), [
    ("auth_failed", False), ("auth_failed", True), ("rate_limited", True),
    ("blocked", True), ("timeout", True), ("network_error", True), ("upstream_error", True)])
def test_browser_errors_stop_the_search(monkeypatch, code, dispatched):
    scripts = session_result(monkeypatch, {"error": code, "dispatched": dispatched})
    with pytest.raises(browser.BrowserError) as exc:
        with browser.Searcher(Client(min_interval=1, max_requests=2), {}) as session:
            session.page("q", "Latest", None, 20)
    assert exc.value.code == code
    assert len(scripts) == 2 and "task.finish" in scripts[-1]
    assert session.client.requests_made == 1 + dispatched


def test_one_request_cannot_open_browser():
    with pytest.raises(browser.CookieError, match="--max-requests 2 or higher"):
        with browser.Searcher(Client(min_interval=1, max_requests=1), {}):
            pass


@pytest.mark.parametrize("release", [True, False])
def test_browser_commands_wait_for_lock(release):
    elapsed = 0
    def sleep(seconds):
        nonlocal elapsed
        assert seconds == 1
        elapsed += seconds
        if release and elapsed == 3:
            holder.lock.close()

    waiter = Client(min_interval=1, max_requests=2, sleep=sleep, clock=lambda: elapsed)
    with browser.Searcher(Client(min_interval=1, max_requests=2), {}) as holder:
        if release:
            with browser.ChromeSearcher(waiter, {}, []):
                assert elapsed == 3
        else:
            with pytest.raises(browser.CookieError, match="another X browser command"):
                with browser.Searcher(waiter, {}):
                    pytest.fail("acquired a busy browser")
            assert elapsed == 60


def test_missing_executable(monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(browser.CookieError, match="ego-browser is missing"):
        browser.execute("unused")


def test_stopped_browser_hides_transcript(monkeypatch):
    monkeypatch.setattr(ego, "PLATFORM", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess([], 1, "", "private detail"))
    with pytest.raises(browser.BrowserError, match="open -a") as exc:
        browser.execute("unused")
    assert "private detail" not in str(exc.value)


def test_remedy_preserves_query_and_flags(run_x, monkeypatch):
    import shlex
    from rsrc.channels import x
    monkeypatch.setattr(x.shutil, "which", lambda _: "ego-browser")
    query = """a 'quoted' query; $(whoami)"""
    argv = ["search", "--top", "--since", "2026-11-01", "--per-window", "10", "--", query]
    code, result, _ = run_x(argv, lambda *_: (503, b""))
    assert code == 1
    command = result["error"]["message"].split("run: ")[-1]
    assert shlex.split(command) == ["rsrc", "x", "search", "--backend", "x-browser", "--since",
                                    "2026-11-01", "--per-window", "10", "--top", "--", query]


def test_no_browser_repair_command(run_x, monkeypatch):
    from rsrc.channels import x
    monkeypatch.setattr(x.shutil, "which", lambda _: None)
    monkeypatch.setattr(ego, "PLATFORM", "darwin")
    code, result, _ = run_x(["search", "q"], lambda *_: (503, b""))
    assert code == 1 and "ego-browser is unavailable" in result["error"]["message"]
    assert result["error"]["message"].endswith("open https://lite.ego.app")


def test_cli_browser_error_has_no_fallback(run_x, monkeypatch):
    session_result(monkeypatch, {"error": "rate_limited"})
    code, result, _ = run_x(["search", "q", "--backend", "x-browser"], None)
    assert code == 1 and not result["ok"] and result["error"]["code"] == "rate_limited"
    assert [a["backend"] for a in result["meta"]["attempts"]] == ["x-browser"]


@pytest.mark.parametrize(("cap", "success", "reason"), [
    (2, False, "max-requests stopped"), (6, False, "every SearchTimeline"),
    (3, True, None)])
def test_rejected_id(monkeypatch, tmp_path, cap, success, reason):
    ids = []
    def execute(script, timeout=None):
        if not script.startswith("const INPUT"):
            return []
        ids.append(json.loads(script.splitlines()[0][14:-1])["id"])
        data = {"tweets": [], "cursor": None} if success and len(ids) == 2 else {"error": "query_id_rejected"}
        return ["RSRC_X " + json.dumps(data)]
    monkeypatch.setattr(browser, "execute", execute)
    with browser.Searcher(Client(min_interval=1, max_requests=cap), {"XDG_CACHE_HOME": str(tmp_path)}) as session:
        if reason:
            with pytest.raises(search.SearchError, match=reason):
                session.page("test", "Top", None, 1)
        else:
            assert session.page("test", "Top", None, 1) == ([], None)
            assert search._read_cache(session.cache_path) == ids[-1]
    assert ids == list(search.QUERY_IDS[:len(ids)])
    assert session.client.requests_made == 1 + len(ids)


def test_verification_handoff(monkeypatch):
    scripts = session_result(monkeypatch, {"error": "blocked", "handedOff": True, "dispatched": False})
    with pytest.raises(browser.BrowserError, match="verification"):
        with browser.Searcher(Client(min_interval=1, max_requests=2), {}) as session:
            session.page("q", "Latest", None, 20)
    assert len(scripts) == 1


@pytest.mark.parametrize("during_execute", [False, True])
def test_exception_finishes_owned_space(monkeypatch, during_execute):
    calls = []
    def execute(script, timeout=None):
        calls.append(script)
        if len(calls) == 1 and during_execute:
            raise browser.BrowserError("timeout", "timeout")
        return ['RSRC_X {"tweets":[],"cursor":"next"}']
    monkeypatch.setattr(browser, "execute", execute)
    with pytest.raises((RuntimeError, browser.BrowserError)):
        with browser.Searcher(Client(min_interval=1, max_requests=3), {}) as session:
            session.page("q", "Latest", None, 20)
            raise RuntimeError("between pages")
    assert len(calls) == 2 and "task.finish" in calls[-1]


def test_browser_output_with_unicode_line_separators_is_not_truncated(run_x, monkeypatch):
    doc = json.loads((FIXTURES / "x_graphql_latest.json").read_text(encoding="utf-8"))
    timeline = doc["data"]["search_by_raw_query"]["search_timeline"]["timeline"]
    tweets = [entry["content"]["itemContent"]["tweet_results"]["result"]
              for instruction in timeline["instructions"] for entry in instruction.get("entries", [])
              if "tweet_results" in entry["content"].get("itemContent", {})]
    tweet = json.loads(json.dumps(tweets[0]))
    tweet["legacy"]["full_text"] = "line one\u2028line two\u2029line three\u0085end"
    raw_line = "RSRC_X " + json.dumps({"tweets": [tweet], "cursor": None}, ensure_ascii=False) + "\n"

    def fake_run(argv, **kwargs):
        if kwargs.get("input", "").startswith("const INPUT"):
            return subprocess.CompletedProcess(argv, 0, "", raw_line)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    code, result, _ = run_x(["search", "q", "--backend", "x-browser"], None)
    assert code == 0 and result["ok"] is True and result["error"] is None
    assert len(result["items"]) == 1
    assert result["items"][0]["text"] == "line one\u2028line two\u2029line three\u0085end"


def test_invalid_browser_json_returns_upstream_error(run_x, monkeypatch):
    monkeypatch.setattr(browser, "execute", lambda script, *_: ["RSRC_X {not json"] if script.startswith("const INPUT") else [])
    code, result, _ = run_x(["search", "q", "--backend", "x-browser"], None)
    assert code == 1 and result["ok"] is False and result["error"]["code"] == "upstream_error"
    assert "internal error" not in result["error"]["message"]
    assert [a["backend"] for a in result["meta"]["attempts"]] == ["x-browser"]


@pytest.mark.parametrize("action", ["search", "timeline"])
@pytest.mark.parametrize("limited,remaining,reset,retry", [
    (True, 0, 600, "00:10"), (True, None, None, "00:15"), (True, 0, 86400, "01:00"),
    (False, 5, 600, "00:10"), (False, 5, None, "00:15"), (False, 6, 600, None),
])
def test_browser_account_pause(run_x, monkeypatch, action, limited, remaining, reset, retry):
    now = 1893456000
    monkeypatch.setattr(account, "time", lambda: now)
    reply = {"requests": 3, "tweets": [], "cursor": None,
             "account": {"rest_id": "123", "core": {"screen_name": "sama"}},
             "rate": {"remaining": remaining, "reset": now + reset if reset else None}}
    if limited:
        reply["error"] = "rate_limited"
    scripts = session_result(monkeypatch, reply)
    code, doc, _ = run_x([action, "sama", "--backend", "x-browser"], None)
    if limited:
        assert code == 1 and doc["error"]["code"] == "rate_limited"
        assert doc["meta"]["retry_at"] == f"2030-01-01T{retry}:00Z"
        assert doc["meta"]["retry_at"] in doc["error"]["message"]
    else:
        assert doc["ok"]
    assert len(scripts) == 2
    scripts.clear()
    for command in ("search", "timeline"):
        scripts.clear()
        code, doc, _ = run_x([command, "sama", "--backend", "x-browser"], None)
        if limited or (retry and command == action):
            assert code == 1 and doc["error"]["code"] == "rate_limited"
            assert doc["meta"]["attempts"][0]["requests"] == 0 and not scripts
            assert doc["meta"]["retry_at"] == f"2030-01-01T{retry}:00Z"
            assert doc["meta"]["retry_at"] in doc["error"]["message"]
            assert f"X {command} paused. No request was sent" in doc["error"]["message"]
        else:
            assert (doc["ok"] or doc["error"]["code"] != "rate_limited") and scripts
    now += 3600
    scripts = session_result(monkeypatch, {"tweets": [], "cursor": None})
    assert run_x(["search", "q", "--backend", "x-browser"], None)[1]["ok"] and scripts


def test_rate_limit_never_shortens_the_other_commands_pause(run_x, monkeypatch):
    now = int(account.time())
    session_result(monkeypatch, {"tweets": [], "cursor": None, "rate": {"remaining": 5, "reset": now + 900}})
    run_x(["search", "q", "--backend", "x-browser"], None)
    session_result(monkeypatch, {"requests": 3, "error": "rate_limited", "rate": {"remaining": 0, "reset": now + 300}})
    assert run_x(["timeline", "sama", "--backend", "x-browser"], None)[1]["meta"]["retry_at"] == account.retry_at(now + 300)
    _, doc, _ = run_x(["search", "q", "--backend", "x-browser"], None)
    assert doc["meta"]["retry_at"] == account.retry_at(now + 900)


@pytest.fixture
def slept(monkeypatch):
    """Fake time that moves only when a command sleeps. The lock must be free for others meanwhile."""
    now, naps = [1893456000], []

    def sleep(seconds):
        if seconds > 5:
            with (Path.home() / ".cache/rsrc/x-browser.lock").open("a") as lock:
                browser._lock(lock)
            naps.append(seconds)
        now[0] += seconds
    monkeypatch.setattr(account, "time", lambda: now[0])
    return now, naps, sleep


def run_waiting(capsys, sleep, *argv):
    code = cli.main(["x", *argv, "--backend", "x-browser"], cli.Context(environ={}, transport=None, sleep=sleep))
    return code, json.loads(capsys.readouterr().out)


def test_wait_finishes_a_search_the_budget_cut_short(capsys, monkeypatch, slept):
    now, naps, sleep = slept
    windows = []

    def execute(script, timeout=None):
        if not script.startswith("const INPUT"):
            return []
        windows.append(script)
        low = len(windows) == 2
        return ["RSRC_X " + json.dumps({"tweets": [], "cursor": None,
                                        "rate": {"remaining": 5 if low else 40, "reset": now[0] + 600}})]
    monkeypatch.setattr(browser, "execute", execute)
    search_args = ["search", "q", "--since", "2026-01-01", "--until", "2026-01-29"]
    code, doc = run_waiting(capsys, sleep, *search_args)
    assert len(windows) == 2 and doc["meta"]["truncated"] == "rate_limited" and not naps
    windows.clear()
    (Path.home() / ".cache/rsrc/x-account.json").unlink()
    code, doc = run_waiting(capsys, sleep, *search_args, "--wait")
    assert len(windows) == 4 and not doc["meta"].get("truncated") and "retry_at" not in doc["meta"]
    assert len(naps) == 1 and 600 <= naps[0] <= 602


@pytest.mark.parametrize("action", ["search", "timeline"])
def test_wait_starts_a_paused_command_after_the_reset(capsys, monkeypatch, slept, action):
    now, naps, sleep = slept
    path = Path.home() / ".cache/rsrc/x-account.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    account.save(path, "x-browser", account.COMMANDS, now[0] + 300)
    scripts = session_result(monkeypatch, {"requests": 3, "tweets": [], "cursor": None,
                                           "account": {"rest_id": "1", "core": {"screen_name": "sama"}}})
    code, doc = run_waiting(capsys, sleep, action, "sama", "--wait")
    assert doc["ok"] and scripts and len(naps) == 1
    assert any("Waited for X" in note for note in doc["meta"]["notes"])


def test_wait_ends_after_an_hour_and_keeps_its_posts(capsys, monkeypatch, slept):
    now, naps, sleep = slept

    def execute(script, timeout=None):  # every page finds the budget spent again
        return ["RSRC_X " + json.dumps({"tweets": [], "cursor": None, "rate": {"remaining": 5, "reset": now[0] + 900}})]
    monkeypatch.setattr(browser, "execute", execute)
    code, doc = run_waiting(capsys, sleep, "search", "q", "--since", "2026-01-01", "--until", "2026-12-01", "--wait")
    assert doc["meta"]["truncated"] == "rate_limited" and doc["meta"]["retry_at"]
    assert sum(naps) <= 3600


def test_wait_honors_a_pause_it_could_not_save(capsys, monkeypatch, slept):
    now, naps, sleep = slept
    monkeypatch.setattr(account, "save", lambda *args: (_ for _ in ()).throw(OSError()))
    pages = iter([5, 40, 40, 40])

    def execute(script, timeout=None):
        if not script.startswith("const INPUT"):
            return []
        return ["RSRC_X " + json.dumps({"tweets": [], "cursor": None,
                                        "rate": {"remaining": next(pages), "reset": now[0] + 600}})]
    monkeypatch.setattr(browser, "execute", execute)
    code, doc = run_waiting(capsys, sleep, "search", "q", "--since", "2026-01-01", "--until", "2026-01-15", "--wait")
    assert doc["ok"] and len(naps) == 1 and naps[0] >= 600


@pytest.mark.parametrize("cap, reason", [("3", "request_cap"), ("9", "rate_limited")])
def test_wait_stops_with_partial_results_when_it_cannot_go_on(capsys, monkeypatch, slept, cap, reason):
    now, naps, sleep = slept

    def execute(script, timeout=None):
        if not script.startswith("const INPUT"):
            raise browser.BrowserError("blocked", "the tab will not close")
        return ["RSRC_X " + json.dumps({"tweets": [], "cursor": None, "rate": {"remaining": 5, "reset": now[0] + 600}})]
    monkeypatch.setattr(browser, "execute", execute)
    code, doc = run_waiting(capsys, sleep, "search", "q", "--since", "2026-01-01", "--until", "2026-01-15",
                            "--wait", "--max-requests", cap)
    assert doc["meta"]["truncated"] == reason and doc["error"] is None and not naps


def test_wait_resumes_a_timeline_the_budget_cut_short(capsys, monkeypatch, slept):
    now, naps, sleep = slept
    who = {"rest_id": "1", "core": {"screen_name": "sama"}, "legacy": {}}
    configs = []

    def execute(script, timeout=None):
        if not script.startswith("const INPUT"):
            return []
        configs.append(json.loads(script.split("const INPUT = ", 1)[1].split(";\n", 1)[0]))
        first = {"account": who, "tweets": [], "cursor": "next", "requests": 2, "truncated": "rate_limited",
                 "rate": {"remaining": 5, "reset": now[0] + 600}}
        rest = {"account": who, "tweets": [], "requests": 2, "rate": {"remaining": 40, "reset": now[0] + 600}}
        return ["RSRC_X " + json.dumps(rest if len(configs) == 2 else first)]
    monkeypatch.setattr(browser, "execute", execute)
    code, doc = run_waiting(capsys, sleep, "timeline", "sama", "--wait")
    assert doc["ok"] and not doc["meta"].get("truncated") and len(naps) == 1
    assert configs[1]["resume"] == {"account": who, "tweets": [], "cursor": "next"}
    assert configs[1]["maxRequests"] == 3 and doc["meta"]["attempts"][0]["requests"] == 4


def test_wait_does_not_retry_a_refusal_from_x(capsys, monkeypatch, slept):
    now, naps, sleep = slept
    session_result(monkeypatch, {"error": "rate_limited", "rate": {"remaining": 0, "reset": now[0] + 600}})
    code, doc = run_waiting(capsys, sleep, "search", "q", "--wait")
    assert code == 1 and doc["error"]["code"] == "rate_limited" and not naps


@pytest.mark.parametrize("contents", [b"{", b"[]", b'\xff', b'{"x-browser":{"paused_until":"later"}}'])
def test_malformed_browser_state_does_not_block_search(run_x, monkeypatch, contents):
    path = Path.home() / ".cache/rsrc/x-account.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents)
    scripts = session_result(monkeypatch, {"tweets": [], "cursor": None})
    assert run_x(["search", "q", "--backend", "x-browser"], None)[1]["ok"] and scripts


def test_browser_search_keeps_low_budget_page_without_starting_next_window(run_x, monkeypatch):
    reply = {"tweets": [], "cursor": None, "rate": {"remaining": 5, "reset": int(account.time()) + 600}}
    scripts = session_result(monkeypatch, reply)
    _, doc, _ = run_x(["search", "q", "--backend", "x-browser", "--since", "2026-01-01",
                       "--until", "2026-02-01"], None)
    assert doc["ok"] and doc["meta"]["truncated"] == "rate_limited"
    assert doc["meta"]["retry_at"] == account.retry_at(reply["rate"]["reset"])
    assert doc["meta"]["attempts"][0]["requests"] == 2 and len(scripts) == 2


@pytest.mark.parametrize("backend", ["x-chrome", "x-browser"])
def test_unavailable_lock_stops_browser(run_x, backend):
    (Path.home() / ".cache").mkdir(exist_ok=True)
    (Path.home() / ".cache/rsrc").touch()
    code, doc, _ = run_x(["search", "q", "--backend", backend], None)
    assert code == 2 and doc["error"]["code"] == "config"
    assert "write access" in doc["error"]["message"] and not doc["meta"]["attempts"]


def test_cleanup_failure_keeps_rate_limit(run_x, monkeypatch):
    def execute(script, timeout=None):
        if script.startswith("const INPUT"):
            return ['RSRC_X {"error":"rate_limited"}']
        raise browser.BrowserError("blocked", "cleanup failed")
    monkeypatch.setattr(browser, "execute", execute)
    code, doc, _ = run_x(["search", "q", "--backend", "x-browser"], None)
    assert code == 1 and doc["error"]["code"] == "rate_limited"
    assert doc["meta"]["retry_at"] in doc["error"]["message"]
    assert "cleanup" in doc["meta"]["notes"][0]
