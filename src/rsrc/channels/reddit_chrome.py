"""The `reddit-chrome` backend: the Ego page script's DOM readers, driven over Chrome's debugging
protocol in the dedicated rsrc Chrome profile (the one `rsrc x connect` and `rsrc reddit connect` open).

Reddit answers a logged-out or headless browser with a "Prove your humanity" page (seen 2026-12-02),
so this needs a visible Chrome signed in to Reddit, the same arrangement Ego Lite provides on macOS and Windows.
`load` returns the same page dict `reddit_page.js` prints, so rsrc.channels.reddit maps both alike.
Batched thread reads load one tab after another instead of in parallel.
"""

import json
import re
import time
from pathlib import Path

from rsrc import chrome
from rsrc.channels.x import connection
from rsrc.channels.x.auth import CookieError

PAGE_SCRIPT = Path(__file__).with_name("reddit_page.js")
BACKEND = "reddit-chrome"
LOGIN_URL = "https://www.reddit.com/login/"
UNIT = '[data-testid="sdui-post-unit"]'
FEED_POST = "shreddit-feed shreddit-post"
NAVIGATE_TIMEOUT = 30
RENDER_TIMEOUT = 15
SCROLL_TIMEOUT = 8
POLL = 0.25


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def function(name: str) -> str:
    """The source of one top-level `function NAME(...) {...}` in reddit_page.js."""
    source = PAGE_SCRIPT.read_text(encoding="utf-8")
    match = re.search(rf"^function {name}\(.*?^}}$", source, re.MULTILINE | re.DOTALL)
    if not match:
        raise RuntimeError(f"reddit_page.js has no top-level function {name}")
    return match.group(0)


def call(name, *args) -> str:
    """An expression that calls a page-script function with JSON arguments."""
    return f"({function(name)})({', '.join(json.dumps(a) for a in args)})"


def open_tab(environ, notes):
    """An entered chrome.Tab on the configured Chrome, or Failure("config")."""
    try:
        endpoint, started = connection.resolve(environ, BACKEND)
    except CookieError as e:
        raise Failure("config", str(e)) from None
    except chrome.ChromeError as e:
        raise Failure("config", str(e)) from None
    except OSError:
        raise Failure(
            "config", "Could not start Chrome or read its connection settings."
        ) from None
    if started:
        notes.append(connection.STARTED)
    try:
        return chrome.Tab(endpoint).__enter__()
    except chrome.ChromeError as e:
        raise Failure("config", str(e)) from None


def load(environ, input_, notes, sleep=time.sleep, clock=time.monotonic) -> dict:
    """Run one `search`, `listing`, `read` or `batch` request; Failure on a browser or connection error."""
    tab = open_tab(environ, notes)
    try:
        if input_["action"] == "batch":
            return batch(tab, input_, sleep, clock)
        return page(tab, input_, sleep, clock)
    except chrome.ChromeError as e:
        timed_out = "timed out" in str(e)
        raise Failure(
            "timeout" if timed_out else "upstream_error", f"Google Chrome: {e}"
        ) from None
    finally:
        tab.__exit__(None, None, None)


def wait(tab, expression, timeout, sleep, clock) -> bool:
    """Poll `expression` until it is truthy; False when `timeout` seconds pass first."""
    deadline = clock() + timeout
    while True:
        if tab.evaluate(expression):
            return True
        if clock() >= deadline:
            return False
        sleep(POLL)


def navigate(tab, url, sleep, clock) -> None:
    """Load `url` and wait for its document, never the one it replaces: a new document has a new
    `performance.timeOrigin`. ChromeError on a load error or timeout."""
    origin = tab.evaluate("performance.timeOrigin")
    answer = tab.call("Page.navigate", {"url": url})
    if "errorText" in answer:
        raise chrome.ChromeError(f"Chrome could not load {url}: {answer['errorText']}")
    ready = f"performance.timeOrigin !== {json.dumps(origin)} && document.readyState === 'complete'"
    if not wait(tab, ready, NAVIGATE_TIMEOUT, sleep, clock):
        raise chrome.ChromeError(f"Chrome timed out loading {url}")


def page(tab, input_, sleep, clock) -> dict:
    """reddit_page.js `loadPage`, step for step."""
    out = {
        "loads": 0,
        "url": None,
        "title": None,
        "page_text": None,
        "search_page": False,
        "posts": [],
        "post": None,
        "comments": [],
    }
    navigate(tab, input_["url"], sleep, clock)
    out["loads"] = 1
    guarded = input_.get("comment_search") or input_.get("comment")
    status_expr = (
        "performance.getEntriesByType('navigation')[0]?.responseStatus ?? null"
    )
    if guarded:
        out["status"] = tab.evaluate(status_expr)
    denied = out.get("status") in (401, 403, 429)
    pagination_status, forgiven = None, 0
    if not denied and input_["action"] == "search":
        wait(
            tab,
            f"!!document.querySelector({json.dumps(UNIT + ', search-results-page-tabs')})",
            RENDER_TIMEOUT,
            sleep,
            clock,
        )
        out["posts"] = tab.evaluate(call("readSearch"))
        # Reddit renders about 7 results and loads more only as the page scrolls.
        for _ in range(input_["max_scrolls"]):
            if len(out["posts"]) >= input_["limit"]:
                break
            before = len(out["posts"])
            tab.evaluate("window.scrollTo(0, document.body.scrollHeight), true")
            wait(
                tab,
                f"document.querySelectorAll({json.dumps(UNIT)}).length > {before}",
                SCROLL_TIMEOUT,
                sleep,
                clock,
            )
            asked = tab.evaluate("performance.now()")
            following = tab.evaluate(call("readSearch"))
            pagination_status = tab.evaluate(call("failedLoad", 0 if len(following) < before else forgiven))
            if before and not following:
                out["lost_results"] = True
                out["loads"] += 1
                break
            if len(following) >= before:
                out["posts"] = following
            if (pagination_status or 0) >= 500 and len(following) > before:  # an extra request failed
                pagination_status = None
                forgiven = asked  # not a failure that ended after these posts were read
            if pagination_status:
                out["loads"] += 1
                break
            if len(following) <= before:
                break
            out["loads"] += 1
    elif not denied and input_["action"] == "listing":
        wait(tab, f"!!document.querySelector({json.dumps(FEED_POST)})", RENDER_TIMEOUT, sleep, clock)
        out["posts"] = tab.evaluate(call("readListing", input_["attrs"]))
        # A feed renders its first posts and loads more only as the page scrolls.
        for _ in range(input_["max_scrolls"]):
            before = len(out["posts"])
            if before >= input_["limit"] or not before:
                break
            tab.evaluate("window.scrollTo(0, document.body.scrollHeight), true")
            wait(
                tab,
                f"document.querySelectorAll({json.dumps(FEED_POST)}).length > {before}",
                SCROLL_TIMEOUT,
                sleep,
                clock,
            )
            asked = tab.evaluate("performance.now()")
            following = tab.evaluate(call("readListing", input_["attrs"]))
            pagination_status = tab.evaluate(call("failedLoad", 0 if len(following) < before else forgiven))
            if not following:  # a failed request can empty the feed: keep what was read
                out["lost_results"] = True
                out["loads"] += 1
                out.update(tab.evaluate(call("readGate")))
                break
            if len(following) >= before:
                out["posts"] = following
            if (pagination_status or 0) >= 500 and len(following) > before:  # an extra request failed
                pagination_status = None
                forgiven = asked  # not a failure that ended after these posts were read
            if pagination_status:
                out["loads"] += 1
                break
            if len(following) <= before:
                break
            out["loads"] += 1
        if not out["posts"]:
            out.update(tab.evaluate(call("readGate")))
            pagination_status = tab.evaluate(call("failedLoad"))
    elif not denied:
        wait(
            tab,
            call("threadReady", input_.get("comment")),
            RENDER_TIMEOUT,
            sleep,
            clock,
        )
        if input_["comments"] and not input_.get("comment"):
            wait(tab, call("commentsReady"), SCROLL_TIMEOUT, sleep, clock)
        out.update(tab.evaluate(call("readThread", input_["attrs"])))
        out["comments_status"] = tab.evaluate(call("failedLoad"))
        # The page of a comment that does not exist shows the post and no comment section.
        if input_.get("comment"):
            out["comment_tree"] = tab.evaluate(
                "!!document.querySelector('shreddit-comment-tree')"
            )
    out.update(tab.evaluate(call("pageState")))
    # A failed pagination request may have a different status than the main document.
    if pagination_status:
        out["status"] = pagination_status
    return out


def batch(tab, input_, sleep, clock) -> dict:
    """reddit_page.js `loadBatch`, one thread after another in the same tab."""
    markers = [*input_["block_markers"], *input_["rate_markers"]]
    probe = (
        "(() => {"
        "if (location.href === 'about:blank') return null;"
        f"if (!({function('previewReady')})({json.dumps(markers)})) return {{waiting: true}};"
        f"const state = ({function('pageState')})();"
        f"if (![401, 403, 429].includes(state.status)) Object.assign(state, "
        f"({function('readThread')})({json.dumps(input_['attrs'])}));"
        "return state; })()"
    )
    rows = [{"cancelled": True} for _ in input_["urls"]]
    navigated = 0
    for index, url in enumerate(input_["urls"]):
        started = clock()  # each thread is timed from its own navigation
        navigated += 1
        try:
            navigate(tab, url, sleep, clock)
            row, wall = None, False
            loaded = clock()
            render_deadline = None
            while row is None:
                state = tab.evaluate(probe)
                if state and render_deadline is None:
                    render_deadline = clock() + RENDER_TIMEOUT
                if (
                    state
                    and state.get("post")
                    and not state["post"].get("removal_notice")
                ):
                    comments = state.get("comments") or []
                    if (not state.get("comment_sort") and comments) or (
                        len(comments) < 3 and not state.get("complete_tree")
                    ):
                        state["waiting"] = clock() < render_deadline
                        if not state["waiting"]:
                            state["shortfall"] = "deadline"
                    elif len(comments) < 3:
                        state["shortfall"] = "complete"
                if state and not state.get("waiting"):
                    text = f"{state.get('title')}\n{state.get('page_text')}".lower()
                    wall = (
                        state.get("status") in (401, 403, 429)
                        or state.get("login_wall")
                        or (
                            not state.get("post")
                            and not state.get("community_gate")
                            and any(m in text for m in markers)
                        )
                    )
                    row = {"page": state}
                    break
                if clock() >= (render_deadline or loaded + 2 * RENDER_TIMEOUT):
                    raise chrome.ChromeError("thread timed out")
                sleep(POLL)
        except chrome.ChromeError as e:
            row, wall = (
                {"error": "timeout" if "timed out" in str(e) else "upstream_error"},
                False,
            )
        rows[index] = {**row, "ms": int((clock() - started) * 1000)}
        if wall:
            break
    # Threads after a block were never navigated, so they are not counted as requested.
    return {"loads": navigated, "rows": rows}
