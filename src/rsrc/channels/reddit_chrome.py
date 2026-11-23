"""Load Reddit documents in command-owned Chrome tabs."""
import json
import time
from contextlib import ExitStack
from pathlib import Path

from rsrc import checks, chrome
from rsrc import envelope as env
from rsrc.channels.x import auth, connection

BACKEND = "reddit-chrome"
MISSING = "Reddit needs a browser connection. Run rsrc browser connect."
INVALID = "Invalid Chrome connection settings. Run rsrc browser connect again."
UNREACHABLE = "Cannot reach the connected Chrome. Start it or run rsrc browser connect."
CHALLENGE = ("Reddit showed a verification challenge in Google Chrome. Stop here. "
             "If you are signed out, sign in to Reddit in that Chrome window before using rsrc.")
DOM = Path(__file__).with_name("reddit_dom.js")
POLL_INTERVAL = .08
COMMENT_RENDER_WAIT = 1.25


class SetupError(Exception):
    pass


def settings(environ):
    try:
        config = auth.chrome_settings(environ)
    except auth.CookieError:
        raise SetupError(INVALID) from None
    if not config:
        raise SetupError(MISSING)
    return config


def endpoint_for(environ, *, start):
    endpoint, managed = settings(environ)
    try:
        if managed:
            if start:
                endpoint, _ = connection.managed_browser(environ, setup="browser connect")
            else:
                endpoint = connection.active(connection.profile_path(environ))
                if not endpoint:
                    raise SetupError(UNREACHABLE)
        else:
            chrome.discover(endpoint)
    except (chrome.ChromeError, auth.CookieError, OSError):
        raise SetupError(UNREACHABLE) from None
    return endpoint


def snapshot_expression(action, attrs, rate_markers):
    args = json.dumps([action, attrs, checks.BLOCK_MARKERS, rate_markers])
    return f"(() => {{\n{DOM.read_text()}\nreturn chromeSnapshot(...{args});\n}})()"


def observe(tab, expression):
    return tab.evaluate(expression) or {}


def poll(tab, expression, sleep, ready, seconds):
    deadline = time.monotonic() + seconds
    while True:
        state = observe(tab, expression)
        if state.get("refused") or ready(state) or time.monotonic() >= deadline:
            return state
        sleep(POLL_INTERVAL)


def read_page(tab, request, expression, sleep, attempt):
    page = poll(tab, expression, sleep, lambda state: state.get("ready"), 15)
    if page.get("refused"):
        return page
    if request["action"] == "read":
        return wait_for_comments(tab, page, request["limit"], expression, sleep)

    for _ in range(request["max_scrolls"]):
        posts = page.get("posts") or []
        if not posts or len(posts) >= request["limit"]:
            break
        # The scroll and its last refusal check run in the same JS turn.
        scrolled = tab.evaluate(f"""(() => {{
            const state = {expression};
            if (state?.refused) return {{state}};
            window.scrollTo(0, document.body.scrollHeight);
            return {{}};
        }})()""")
        if "state" in scrolled:
            return {**scrolled["state"], "posts": posts}

        next_page = poll(tab, expression, sleep, lambda state: len(state.get("posts", [])) > len(posts)
                         or (state.get("ready") and not state.get("posts")), 8)
        if next_page.get("refused") or len(next_page.get("posts", [])) > len(posts):
            attempt["requests"] += 1
        if next_page.get("refused"):
            return {**next_page, "posts": posts}
        if not next_page.get("posts"):
            return {**next_page, "posts": posts, "lost_results": True}
        if len(next_page["posts"]) <= len(posts):
            break
        page = next_page
    return page


def wait_for_comments(tab, page, limit, expression, sleep):
    post = page.get("post")
    if not limit or not post or post.get("removal_notice"):
        return page
    count = post["attrs"].get("comment-count", "")
    target = min(limit, int(count)) if count.isascii() and count.isdecimal() else 0
    if len(page.get("comments", [])) >= target:
        return page
    # Chrome can fire load while the thread is still rendering. Allow DOM updates
    # without scrolling, clicking, or making another request.
    latest = poll(tab, expression, sleep, lambda state: len(state.get("comments", [])) >= target
                  or (state.get("post") or {}).get("removal_notice"), COMMENT_RENDER_WAIT)
    if latest.get("refused"):
        return latest
    if latest.get("post"):
        page = latest
    rendered = len(page.get("comments", []))
    if rendered < target and not page["post"].get("removal_notice"):
        page["render_shortfall"] = [rendered, target]
    return page


def batch(stack, endpoint, urls, expression, sleep, attempt):
    tabs = [stack.enter_context(chrome.OwnedTab(endpoint)) for _ in urls]
    rows = [{"cancelled": True} for _ in urls]
    started = time.monotonic()
    pending = {}
    # Start each navigation before inspecting responses. Only this initial group can
    # be in flight together. The first refusal returns directly to the tab cleanup.
    for i, (tab, url) in enumerate(zip(tabs, urls, strict=True)):
        attempt["requests"] += 1
        try:
            tab.start_navigation(url)
        except chrome.ChromeError:
            rows[i] = {"error": "upstream_error", "ms": env.elapsed_ms(started)}
        else:
            pending[i] = None

    # Read replies only when their socket is ready, so a slow navigation cannot hold
    # up a refusal in another tab.
    navigating = set(pending)
    while pending:
        for i, deadline in list(pending.items()):
            tab = tabs[i]
            now = time.monotonic()
            try:
                if i in navigating:
                    if not tab.navigation_pending():
                        tab.finish_navigation()
                        navigating.remove(i)
                if i in navigating:
                    if now - started < 30:
                        continue
                    rows[i] = {"error": "timeout", "ms": env.elapsed_ms(started)}
                    del pending[i]
                    continue
                state = observe(tab, expression)
            except chrome.ChromeError:
                rows[i] = {"error": "upstream_error", "ms": env.elapsed_ms(started)}
                del pending[i]
                continue
            if state.get("refused"):
                rows[i] = {"page": state, "ms": env.elapsed_ms(started)}
                return {"rows": rows}
            if state and deadline is None:
                deadline = pending[i] = now + 15
            if state.get("ready"):
                post = state.get("post")
                comments = state.get("comments", [])
                if post and not post.get("removal_notice"):
                    if ((comments and not state.get("comment_sort"))
                            or (len(comments) < 3 and not state.get("complete_tree"))):
                        if now < deadline:
                            continue
                        state["shortfall"] = "deadline"
                    elif len(comments) < 3:
                        state["shortfall"] = "complete"
                rows[i] = {"page": state, "ms": env.elapsed_ms(started)}
            elif now < (deadline or started + 30):
                continue
            else:
                rows[i] = {"error": "timeout", "ms": env.elapsed_ms(started)}
            del pending[i]
        if pending:
            sleep(POLL_INTERVAL)
    return {"rows": rows}


def load(ctx, request, rate_markers):
    started = time.monotonic()
    attempt = env.attempt(BACKEND, "ok", 0)
    page, failure = None, None
    try:
        endpoint = endpoint_for(ctx.environ, start=True)
        expression = snapshot_expression(request["action"], request.get("attrs"), rate_markers)
        with ExitStack() as stack:
            if request["action"] == "batch":
                page = batch(stack, endpoint, request["urls"], expression, ctx.sleep, attempt)
            else:
                tab = stack.enter_context(chrome.OwnedTab(endpoint))
                attempt["requests"] += 1
                tab.start_navigation(request["url"])
                tab.finish_navigation()
                page = read_page(tab, request, expression, ctx.sleep, attempt)
    except SetupError as e:
        failure = "config", str(e)
    except (chrome.ChromeError, OSError) as e:
        if str(e) == chrome.UNREACHABLE:
            failure = "config", UNREACHABLE
        else:
            failure = "upstream_error", "Chrome could not read or close the Reddit page."
    if page is not None:
        page["loads"] = attempt["requests"]
    if failure:
        attempt["outcome"] = failure[0]
    attempt["ms"] = env.elapsed_ms(started)
    return page, failure, attempt
