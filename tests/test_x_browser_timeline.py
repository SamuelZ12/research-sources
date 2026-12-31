import http.client
import json
import urllib.request
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest

from rsrc.channels.x import browser
from rsrc.http import TIMEOUT_S, urllib_transport

FIXTURES = Path(__file__).parent / "fixtures"
HANDLE = "sama"


def recorded_page():
    return json.loads((FIXTURES / "x_user_tweets.json").read_text(encoding="utf-8"))


def expected_tweets():
    entries = recorded_page()["timeline"]["timeline"]["instructions"][0]["entries"]
    wrapper = entries[0]["content"]["itemContent"]["tweet_results"]["result"]
    original = wrapper["legacy"]["retweeted_status_result"]["result"]
    return [{"tweet": original, "reposted_by": HANDLE}, *[
        {"tweet": item["item"]["itemContent"]["tweet_results"]["result"]}
        for item in entries[1]["content"]["items"]
    ]]


@pytest.mark.parametrize("backend", ["x-browser", "x-graphql"])
def test_login_selection_and_recorded_reposts(run_x, monkeypatch, backend):
    expected = expected_tweets()
    profile = {"rest_id": "123", "core": {"screen_name": HANDLE}}
    replies = [profile, recorded_page()]
    def transport(method, url, headers, body):
        assert method == "GET" and "cookie" in headers
        return 200, json.dumps({"data": {"user": {"result": replies.pop(0)}}}).encode()
    def execute(script, timeout=None):
        if script.startswith("const INPUT"):
            data = {"account": profile, "tweets": expected, "requests": 3}
            return ["RSRC_X " + json.dumps(data)]
        assert "task.finish" in script
        return []
    monkeypatch.setattr(browser, "execute", execute)
    config = {"RSRC_X_SEARCH": "x-browser"} if backend == "x-browser" else {"AUTH_TOKEN": "test", "CT0": "test"}
    code, doc, _ = run_x(["timeline", HANDLE], transport, config)
    assert code == 0 and doc["backend"] == backend
    assert doc["meta"]["attempts"][0]["requests"] == (3 if backend == "x-browser" else 2)
    account, *posts = doc["items"]
    assert account["id"] == profile["rest_id"]
    assert account["author"] == HANDLE
    assert [p["id"] for p in posts] == [e["tweet"]["rest_id"] for e in expected]
    assert posts[0]["raw"]["reposted_by"] == HANDLE and posts[0]["author"] != HANDLE
    assert all(p["author"] == HANDLE for p in posts[1:])


def test_browser_rate_limit_stops_before_fallback(run_x, monkeypatch):
    monkeypatch.setattr(browser, "execute", lambda *_: ['RSRC_X {"error":"rate_limited","requests":2}'])
    def unexpected(*args):
        pytest.fail("public fallback following rate limit")
    code, doc, _ = run_x(["timeline", HANDLE], unexpected, {"RSRC_X_SEARCH": "x-browser"})
    assert code == 1 and doc["error"]["code"] == "rate_limited"
    assert doc["meta"]["attempts"][0]["requests"] == 2


@pytest.mark.parametrize("error", ["upstream_error", "rate_limited", "network_error", None])
def test_browser_timeline_keeps_posts_read_before_a_failure(run_x, monkeypatch, error):
    """`None`: every page loads, and then the tab will not close."""
    timeouts = []
    def execute(script, timeout=None):
        if script.startswith("const INPUT"):
            timeouts.append(timeout)
            profile = {"rest_id": "123", "core": {"screen_name": HANDLE}}
            return ["RSRC_X " + json.dumps({"account": profile, "tweets": expected_tweets(), "requests": 4,
                                            **({"error": error} if error else {})})]
        if not error:
            raise browser.BrowserError("blocked", "the tab will not close")
        return []
    monkeypatch.setattr(browser, "execute", execute)
    code, doc, _ = run_x(["timeline", HANDLE, "--backend", "x-browser"], None)
    assert code == 1 and doc["error"]["code"] == (error or "blocked")
    assert [item["id"] for item in doc["items"]] == ["123", *[e["tweet"]["rest_id"] for e in expected_tweets()]]
    assert doc["items"][1]["raw"]["reposted_by"] == HANDLE
    assert doc["meta"]["attempts"][0]["requests"] == 4
    assert timeouts == [55]  # the lookup and three feed pages may each take 10 s


def test_cookie_timeline_keeps_posts_read_before_a_failure(run_x):
    page = recorded_page()
    page["timeline"]["timeline"]["instructions"][0]["entries"].append({"content": {"cursorType": "Bottom", "value": "next"}})
    answers = iter([*[(200, json.dumps({"data": {"user": {"result": result}}}).encode())
                      for result in ({"rest_id": "123", "core": {"screen_name": HANDLE}}, page)], (500, b"")])
    code, doc, _ = run_x(["timeline", HANDLE, "--backend", "x-graphql"], lambda *_: next(answers),
                         {"AUTH_TOKEN": "test", "CT0": "test"})
    assert code == 1 and doc["error"]["code"] == "upstream_error"
    assert len(doc["items"]) == 1 + len(expected_tweets())


@pytest.mark.parametrize("status, error", [(500, "upstream_error"), (429, "rate_limited"), (401, "auth_failed")])
def test_fallback_order_keeps_the_first_routes_posts_when_the_second_fails(run_x, status, error):
    fixture = (FIXTURES / "x_fx_timeline.json").read_bytes()
    fx = iter([(200, fixture), *[(500, b"")] * 3])
    config = {"AUTH_TOKEN": "test", "CT0": "test", "RSRC_X_SEARCH": "fxtwitter,x-graphql"}
    code, doc, _ = run_x(["timeline", "mitchellh", "--limit", "50"],
                         lambda _, url, *__: next(fx) if "fxtwitter" in url else (status, b""), config)
    assert code == 1 and doc["backend"] == "x-graphql" and doc["error"]["code"] == error
    assert len(doc["items"]) == 5 and {item["source"] for item in doc["items"]} == {"fxtwitter"}
    assert [a["backend"] for a in doc["meta"]["attempts"]] == ["fxtwitter", "x-graphql"]
    assert doc["meta"]["notes"][-1] == "The items are the ones fxtwitter returned before it failed."


def test_fallback_order_counts_posts_not_the_account(run_x):
    repost = json.loads((FIXTURES / "x_fx_timeline.json").read_bytes())
    repost["results"] = [repost["results"][0] | {"reposted_by": {"screen_name": "mitchellh"}}]
    repost["results"][0]["author"]["screen_name"] = "someone_else"
    fx = iter([(200, json.dumps(repost).encode()), (401, b"")])
    user = {"data": {"user": {"result": {"rest_id": "123", "core": {"screen_name": "mitchellh"}}}}}
    signed_in = iter([(200, json.dumps(user).encode()), (500, b"")])
    config = {"AUTH_TOKEN": "test", "CT0": "test", "RSRC_X_SEARCH": "x-graphql,fxtwitter"}
    _, doc, _ = run_x(["timeline", "mitchellh", "--limit", "50"],
                      lambda _, url, *__: next(fx) if "fxtwitter" in url else next(signed_in), config)
    assert not doc["ok"] and doc["backend"] == "fxtwitter"
    assert [(item["author"], item["source"]) for item in doc["items"]] == [("someone_else", "fxtwitter")]


def test_fallback_order_warns_with_the_posts_it_kept(run_x):
    fx = iter([(200, (FIXTURES / "x_fx_timeline.json").read_bytes()), *[(500, b"")] * 3])
    user = {"data": {"user": {"result": {"rest_id": "123", "core": {"screen_name": "mitchellh"}}}}}
    config = {"AUTH_TOKEN": "test", "CT0": "test", "RSRC_X_SEARCH": "fxtwitter,x-graphql"}
    _, doc, _ = run_x(["timeline", "mitchellh", "--limit", "50"],
                      lambda _, url, *__: next(fx) if "fxtwitter" in url else (200, json.dumps(user).encode()), config)
    posts = len(doc["items"]) - 1
    assert posts and doc["warning"].startswith(f"Partial X timeline: returned {posts} posts")


def test_missing_browser_uses_public_timeline(run_x, monkeypatch):
    def missing(*_):
        raise browser.CookieError("ego-browser unavailable")
    monkeypatch.setattr(browser, "execute", missing)
    fixture = (FIXTURES / "x_fx_timeline.json").read_bytes()
    code, doc, _ = run_x(["timeline", "mitchellh", "--limit", "2"], lambda *_: (200, fixture),
                         {"RSRC_X_SEARCH": "x-browser"})
    assert code == 0 and doc["backend"] == "fxtwitter"
    assert [(a["backend"], a["requests"]) for a in doc["meta"]["attempts"]] == [("x-browser", 0), ("fxtwitter", 1)]


def test_too_small_browser_cap_never_navigates(run_x, monkeypatch):
    monkeypatch.setattr(browser, "execute", lambda *_: pytest.fail("browser started"))
    code, doc, _ = run_x(["timeline", HANDLE, "--max-requests", "2", "--backend", "x-browser"], None)
    assert code == 2 and doc["meta"]["attempts"][0]["requests"] == 0
    assert doc["error"]["code"] == "config" and "--max-requests 3" in doc["error"]["message"]


def test_direct_timeline_keeps_verified_posts_when_capped(run_x):
    page = recorded_page()
    entries = page["timeline"]["timeline"]["instructions"][0]["entries"]
    entries.append({"content": {"cursorType": "Bottom", "value": "next"}})
    replies = [{"rest_id": "123", "core": {"screen_name": HANDLE}}, page]
    def transport(*args):
        return 200, json.dumps({"data": {"user": {"result": replies.pop(0)}}}).encode()
    code, doc, _ = run_x(["timeline", HANDLE, "--max-requests", "2"], transport,
                         {"AUTH_TOKEN": "test", "CT0": "test"})
    assert code == 0 and len(doc["items"]) == 1 + len(expected_tweets())
    assert doc["meta"]["truncated"] == "request_cap"
    assert doc["meta"]["attempts"][0]["requests"] == 2


@pytest.mark.parametrize("status,error", [(200, None), (401, "auth_failed"), (403, "auth_failed"),
                                          (429, "rate_limited"), (302, "blocked")])
def test_direct_timeline_uses_one_connection_and_stops_on_refusal(run_x, monkeypatch, status, error):
    profile = {"rest_id": "123", "core": {"screen_name": HANDLE}}
    responses = []
    for code, result in [(200, profile), (status, recorded_page())]:
        response = BytesIO(json.dumps({"data": {"user": {"result": result}}}).encode())
        response.status = code
        response.headers = {"Location": "https://example.org/"} if code == 302 else {}
        responses.append(response)
    connect = Mock()
    connect.return_value.getresponse.side_effect = responses
    monkeypatch.setattr(http.client, "HTTPSConnection", connect)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    config = {"AUTH_TOKEN": "test", "CT0": "test", "RSRC_X_SEARCH": "x-graphql,fxtwitter"}
    code, doc, _ = run_x(["timeline", HANDLE], urllib_transport, config)
    connect.assert_called_once_with("x.com", timeout=TIMEOUT_S)
    connect.return_value.close.assert_called_once_with()
    assert connect.return_value.request.call_count == doc["meta"]["attempts"][0]["requests"] == 2
    assert len(doc["meta"]["attempts"]) == 1
    if error:
        assert code == 1 and not doc["ok"] and doc["error"]["code"] == error
    else:
        assert code == 0 and [p["id"] for p in doc["items"][1:]] == [
            e["tweet"]["rest_id"] for e in expected_tweets()]


@pytest.mark.parametrize("status,body,error", [
    (200, b" <html>challenge</html>", "blocked"),
    (503, b"<html>challenge</html>", "blocked"),
    (200, b'{"errors":[{"code":326}]}', "blocked"),
    (200, b'{"errors":[{"code":88}]}', "rate_limited"),
    (200, b'{"errors":[{"code":89}]}', "auth_failed"),
])
def test_timeline_warning_stops_before_fallback(run_x, status, body, error):
    profile = {"rest_id": "123", "core": {"screen_name": HANDLE}}
    responses = iter([(200, json.dumps({"data": {"user": {"result": profile}}}).encode()),
                      (status, body)])
    config = {"AUTH_TOKEN": "test", "CT0": "test", "RSRC_X_SEARCH": "x-graphql,fxtwitter"}
    code, doc, _ = run_x(["timeline", HANDLE], lambda *_: next(responses), config)
    assert code == 1 and doc["error"]["code"] == error
    assert [(a["backend"], a["requests"]) for a in doc["meta"]["attempts"]] == [("x-graphql", 2)]


MISSING = [({"data": {}}, "X has no account @sama"),  # live UserByScreenName answers, 2026-12-08
           ({"data": {"user": {"result": {"__typename": "UserUnavailable", "message": "User is suspended",
                                          "reason": "Suspended"}}}}, "X suspended @sama")]


@pytest.mark.parametrize("answer,message", MISSING)
def test_direct_timeline_of_a_missing_account_is_not_found(run_x, answer, message):
    config = {"AUTH_TOKEN": "test", "CT0": "test", "RSRC_X_SEARCH": "x-graphql,fxtwitter"}
    code, doc, _ = run_x(["timeline", HANDLE], lambda *_: (200, json.dumps(answer).encode()), config)
    assert code == 1 and doc["error"] == {"code": "not_found", "message": message}
    assert [(a["backend"], a["requests"]) for a in doc["meta"]["attempts"]] == [("x-graphql", 1)]


@pytest.mark.parametrize("reason,message", [("no_account", MISSING[0][1]), ("suspended", MISSING[1][1])])
def test_browser_timeline_of_a_missing_account_is_not_found(run_x, monkeypatch, reason, message):
    page = json.dumps({"error": "not_found", "reason": reason, "requests": 2})
    monkeypatch.setattr(browser, "execute", lambda script, *_: ["RSRC_X " + page] if "INPUT" in script else [])
    code, doc, _ = run_x(["timeline", HANDLE], None, {"RSRC_X_SEARCH": "x-browser"})
    assert code == 1 and doc["error"] == {"code": "not_found", "message": message}


def test_direct_timeline_ends_on_an_empty_page_that_repeats_its_cursor(run_x):
    # Live answers for @aaruHQ, 2026-12-09, trimmed: the last UserTweets page holds only cursors, and
    # its bottom cursor is the one the page before gave.
    recorded = json.loads((FIXTURES / "x_user_tweets_end.json").read_text(encoding="utf-8"))
    replies = [recorded["UserByScreenName"], *recorded["UserTweets"]]
    def transport(*args):
        return 200, json.dumps({"data": {"user": {"result": replies.pop(0)}}}).encode()
    code, doc, _ = run_x(["timeline", "aaruHQ"], transport, {"AUTH_TOKEN": "test", "CT0": "test"})
    assert code == 0 and doc["ok"] and replies == []
    account, *posts = doc["items"]
    assert account["author"] == "aaruHQ" and doc["meta"]["attempts"][0]["requests"] == 3
    assert [p["id"] for p in posts] == ["2118772342079795332", "2105295849748107567",
                                         "2103151735271231762", "2103151766451999209"]
    assert posts[0]["raw"]["reposted_by"] == "aaruHQ"


def test_direct_timeline_still_rejects_a_repeated_cursor_with_new_posts(run_x):
    recorded = json.loads((FIXTURES / "x_user_tweets_end.json").read_text(encoding="utf-8"))
    first = recorded["UserTweets"][0]
    looped = json.loads(json.dumps(first))
    entries = looped["timeline"]["timeline"]["instructions"][1]["entries"]
    entries[1]["content"]["itemContent"]["tweet_results"]["result"]["rest_id"] = "2105295849748107568"
    replies = [recorded["UserByScreenName"], first, looped]
    def transport(*args):
        return 200, json.dumps({"data": {"user": {"result": replies.pop(0)}}}).encode()
    code, doc, _ = run_x(["timeline", "aaruHQ"], transport, {"AUTH_TOKEN": "test", "CT0": "test"})
    assert code == 1 and doc["error"]["code"] == "upstream_error"


def test_direct_timeline_rejects_a_replayed_page(run_x):
    recorded = json.loads((FIXTURES / "x_user_tweets_end.json").read_text(encoding="utf-8"))
    first = recorded["UserTweets"][0]
    replies = [recorded["UserByScreenName"], first, first]
    def transport(*args):
        return 200, json.dumps({"data": {"user": {"result": replies.pop(0)}}}).encode()
    code, doc, _ = run_x(["timeline", "aaruHQ"], transport, {"AUTH_TOKEN": "test", "CT0": "test"})
    assert code == 1 and doc["error"]["code"] == "upstream_error"
