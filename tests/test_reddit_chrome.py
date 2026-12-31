"""`rsrc reddit` through the `reddit-chrome` backend, with a fake Chrome tab.

The fake answers each expression the backend sends by which page-script function it calls, so the
same recorded DOM reads that test the Ego route test this one, and the two must map alike.
"""

import json

import pytest
from test_reddit import FIXTURES, SEARCH, THREAD, TOP, FakeEgo, best_thread, printed

from rsrc import chrome, cli, proc
from rsrc.channels import reddit, reddit_chrome
from rsrc.channels.x import auth, connection

ADDRESS = "http://127.0.0.1:9333"
HUMAN_CHECK = {
    "url": "https://www.reddit.com/search/?q=q",
    "title": "Reddit - Prove your humanity",
    "page_text": "Prove your humanity\n\nComplete the challenge below and let us know you're a real person.",
    "status": 200,
    "search_page": False,
}


def state_of(fixture):
    return {
        k: fixture[k]
        for k in ("url", "title", "page_text", "search_page", "listing_page")
        if k in fixture
    } | ({"status": fixture["status"]} if "status" in fixture else {})


class FakeTab:
    """Answers by expression. `pages` maps a URL substring to (state, search posts, thread read)."""

    def __init__(self, pages, new_document=True, failed=None):
        self.pages = pages
        self.failed = failed  # the status of a refused request for more results
        self.new_document = new_document
        self.origin = 1000.5
        self.url = "about:blank"
        self.navigations = []
        self.exited = False

    def current(self):
        for key, value in self.pages.items():
            if key in self.url:
                return value
        raise AssertionError(f"no fake page for {self.url}")

    def call(self, method, params=None):
        assert method == "Page.navigate"
        self.url = params["url"]
        self.navigations.append(self.url)
        if self.new_document:
            self.origin += 1
        return {"frameId": "F"}

    def evaluate(self, expression):
        if expression == "performance.timeOrigin":
            return self.origin
        if expression == "performance.now()":
            return 1234.5
        if "document.readyState === 'complete'" in expression:
            # The replaced document is complete too: only the timeOrigin test tells them apart.
            if expression.startswith("performance.timeOrigin !== "):
                return json.loads(expression.split(" ")[2]) != self.origin
            return True
        state, posts, thread = self.current()
        if "function failedLoad" in expression:
            return self.failed
        if "function commentsReady" in expression:
            return True
        if "function previewReady" in expression:
            return {**state, **(thread or {})}
        if "function readSearch" in expression or "function readListing" in expression:
            return posts
        if "function readGate" in expression:
            return {}
        if "function threadReady" in expression:
            return True
        if "function readThread" in expression:
            return thread or {"post": None, "comments": []}
        if "function pageState" in expression:
            return state
        if "search-results-page-tabs" in expression or "scrollTo" in expression:
            return True
        if "shreddit-feed shreddit-post" in expression and ".length >" not in expression:
            return True
        if ".length >" in expression:
            return None
        if "getEntriesByType('navigation')" in expression:
            return state.get("status")
        if "shreddit-comment-tree" in expression:
            return True
        raise AssertionError(f"unexpected expression: {expression[:80]}")

    def __exit__(self, *args):
        self.exited = True


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """The fake page never grows, so each scroll would wait out the real clock."""
    monkeypatch.setattr(reddit_chrome, "SCROLL_TIMEOUT", 0)


@pytest.fixture
def run(monkeypatch, capsys):
    monkeypatch.setattr(cli, "CHANNELS", [reddit])

    def run(argv, tab=None, ego=None, has_ego=False):
        monkeypatch.setattr(reddit, "which", lambda name: name if has_ego else None)
        if tab is not None:
            monkeypatch.setattr(reddit_chrome, "open_tab", lambda environ, notes: tab)
        ctx = cli.Context(environ={}, runner=ego, sleep=lambda s: None)
        code = cli.main(["reddit", *argv], ctx)
        return code, json.loads(capsys.readouterr().out)

    return run


def search_tab():
    return FakeTab({"/search/": (state_of(SEARCH), SEARCH["posts"], None)})


def test_page_functions_are_extracted_from_the_ego_script():
    for name in (
        "readSearch",
        "threadReady",
        "previewReady",
        "pageState",
        "readThread",
        "readListing",
        "readGate",
        "failedLoad",
        "commentsReady",
    ):
        source = reddit_chrome.function(name)
        assert source.startswith(f"function {name}(") and source.endswith("}")
    with pytest.raises(RuntimeError):
        reddit_chrome.function("loadPage2")


def test_search_maps_like_the_ego_route(run):
    connection.save({}, ADDRESS, False, "reddit-chrome")
    code, ego = run(
        ["search", "claude code"], ego=FakeEgo(printed(SEARCH)), has_ego=True
    )
    assert code == 0 and ego["backend"] == "ego-browser"
    tab = search_tab()
    code, out = run(["search", "claude code"], tab)
    assert code == 0 and out["ok"] and out["backend"] == "reddit-chrome"
    assert out["items"] == ego["items"] and len(out["items"]) == 7
    assert tab.navigations == [
        "https://www.reddit.com/search/?q=claude+code&type=posts&t=month&sort=relevance"
    ]
    assert out["meta"]["attempts"][0]["backend"] == "reddit-chrome" and tab.exited


def test_top_maps_like_the_ego_route(run):
    connection.save({}, ADDRESS, False, "reddit-chrome")
    code, ego = run(["top", "LocalLLaMA"], ego=FakeEgo(printed(TOP)), has_ego=True)
    assert code == 0 and ego["backend"] == "ego-browser"
    tab = FakeTab({"/top/": (state_of(TOP), TOP["posts"], None)})
    code, out = run(["top", "LocalLLaMA"], tab)
    assert code == 0 and out["ok"] and out["backend"] == "reddit-chrome"
    assert out["items"] == ego["items"] and len(out["items"]) == 5
    assert tab.navigations == ["https://www.reddit.com/r/LocalLLaMA/top/?t=day"] and tab.exited


@pytest.mark.parametrize("argv, path, fixture", [(["search", "q"], "/search/", SEARCH),
                                                 (["top", "LocalLLaMA"], "/top/", TOP)])
@pytest.mark.parametrize("shown", [True, False])
def test_a_refused_scroll_is_an_error_that_keeps_the_posts(run, argv, path, fixture, shown):
    connection.save({}, ADDRESS, False, "reddit-chrome")
    posts = fixture["posts"] if shown else []
    code, out = run(argv, FakeTab({path: (state_of(fixture), posts, None)}, failed=429))
    assert code == 1 and out["error"]["code"] == "rate_limited" and len(out["items"]) == len(posts)


@pytest.mark.parametrize("argv, path, fixture", [(["search", "q"], "/search/", SEARCH),
                                                 (["top", "LocalLLaMA"], "/top/", TOP)])
def test_a_refused_scroll_that_empties_the_page_keeps_the_posts(run, argv, path, fixture):
    connection.save({}, ADDRESS, False, "reddit-chrome")

    class Emptied(FakeTab):
        def evaluate(self, expression):
            self.scrolled = getattr(self, "scrolled", False) or "scrollTo" in expression
            if self.scrolled and ("function readSearch" in expression or "function readListing" in expression):
                return []
            return super().evaluate(expression)

    code, out = run(argv, Emptied({path: (state_of(fixture), fixture["posts"], None)}, failed=429))
    assert code == 1 and out["error"]["code"] == "rate_limited" and len(out["items"]) == len(fixture["posts"])


@pytest.mark.parametrize("argv, path, fixture", [(["search", "q"], "/search/", SEARCH),
                                                 (["top", "LocalLLaMA"], "/top/", TOP)])
@pytest.mark.parametrize("status, error", [(503, None), (429, "rate_limited")])
def test_only_a_refusal_fails_a_result_that_new_posts_completed(run, argv, path, fixture, status, error):
    connection.save({}, ADDRESS, False, "reddit-chrome")

    class Grows(FakeTab):
        scrolled = False

        def evaluate(self, expression):
            self.scrolled = self.scrolled or "scrollTo" in expression
            read = super().evaluate(expression)
            first = "function readSearch" in expression or "function readListing" in expression
            return read[:3] if first and not self.scrolled else read

    posts = fixture["posts"]
    tab = Grows({path: (state_of(fixture), posts, None)}, failed=status)
    _, out = run([*argv, "--limit", str(len(posts))], tab)
    assert (out["error"] or {}).get("code") == error and len(out["items"]) == len(posts)


@pytest.mark.parametrize("argv, path, fixture", [(["search", "q"], "/search/", SEARCH),
                                                 (["top", "LocalLLaMA"], "/top/", TOP)])
def test_a_server_error_new_posts_made_up_for_does_not_come_back(run, argv, path, fixture):
    connection.save({}, ADDRESS, False, "reddit-chrome")

    class GrowsOnce(FakeTab):
        scrolled = False

        def evaluate(self, expression):
            self.scrolled = self.scrolled or "scrollTo" in expression
            if "function failedLoad" in expression and expression.endswith("(1234.5)"):
                return None
            read = super().evaluate(expression)
            first = "function readSearch" in expression or "function readListing" in expression
            return read[:3] if first and not self.scrolled else read

    posts = fixture["posts"]
    tab = GrowsOnce({path: (state_of(fixture), posts, None)}, failed=503)
    _, out = run([*argv, "--limit", str(len(posts) + 5)], tab)
    assert out["error"] is None and len(out["items"]) == len(posts)


@pytest.mark.parametrize("argv, path, fixture", [(["search", "q"], "/search/", SEARCH),
                                                 (["top", "LocalLLaMA"], "/top/", TOP)])
def test_a_page_that_empties_with_no_failed_request_keeps_the_posts_and_is_an_error(run, argv, path, fixture):
    connection.save({}, ADDRESS, False, "reddit-chrome")

    class Emptied(FakeTab):
        scrolled = False

        def evaluate(self, expression):
            self.scrolled = self.scrolled or "scrollTo" in expression
            if self.scrolled and ("function readSearch" in expression or "function readListing" in expression):
                return []
            return super().evaluate(expression)

    code, out = run(argv, Emptied({path: (state_of(fixture), fixture["posts"], None)}))
    assert code == 1 and out["error"]["code"] == "upstream_error" and len(out["items"]) == len(fixture["posts"])


def test_a_refused_request_for_comments_keeps_the_post(run):
    connection.save({}, ADDRESS, False, "reddit-chrome")
    tab = FakeTab({"/comments/": (state_of(THREAD), [], {**THREAD, "comments": []})}, failed=429)
    code, out = run(["read", "1xootop"], tab)
    assert code == 1 and out["error"]["code"] == "rate_limited" and len(out["items"]) == 1


def test_search_with_comments_finds_results_that_render_after_the_tabs(run):
    connection.save({}, ADDRESS, False, "reddit-chrome")
    thread = SEARCH["posts"][0]["context"]["post"]["id"]

    class Late(FakeTab):
        def evaluate(self, expression):
            if "function readSearch" in expression and not self.scrolled:
                return []
            self.scrolled = self.scrolled or "scrollTo" in expression
            return super().evaluate(expression)

    tab = Late({"/search/": (state_of(SEARCH), SEARCH["posts"][:1], None),
                f"/comments/{thread[3:]}/": ({**state_of(SEARCH), "status": 200}, [], best_thread())})
    tab.scrolled = False
    code, out = run(["search", "q", "--with-comments", "1"], tab)
    assert code == 0 and [item["raw"]["kind"] for item in out["items"]][:2] == ["post", "comment"]


def test_empty_feed_with_a_block_phrase_is_no_results(run):
    connection.save({}, ADDRESS, False, "reddit-chrome")
    feed = {"url": "https://www.reddit.com/r/zzqx/top/?t=hour", "title": "r/zzqx", "status": 200,
            "page_text": "Log in to continue", "search_page": False, "listing_page": True}
    code, out = run(["top", "zzqx", "--time", "hour"], FakeTab({"/top/": (feed, [], None)}))
    assert code == 66 and out["ok"] and out["meta"]["attempts"][0]["outcome"] == "no_results"


def test_read_maps_like_the_ego_route(run):
    connection.save({}, ADDRESS, False, "reddit-chrome")
    thread = {"post": THREAD["post"], "comments": THREAD["comments"]}
    code, ego = run(["read", "1xootop"], ego=FakeEgo(printed(THREAD)), has_ego=True)
    assert code == 0
    tab = FakeTab({"/comments/1xootop/": (state_of(THREAD), [], thread)})
    code, out = run(["read", "1xootop"], tab)
    assert code == 0 and out["backend"] == "reddit-chrome"
    assert out["items"] == ego["items"] and len(out["items"]) > 1


def test_with_comments_reads_threads_in_turn(run):
    connection.save({}, ADDRESS, False, "reddit-chrome")
    first = SEARCH["posts"][0]["context"]["post"]["id"]
    best = best_thread()
    pages = {"/search/": (state_of(SEARCH), SEARCH["posts"], None)}
    for record in SEARCH["posts"][:3]:
        post_id = record["context"]["post"]["id"]
        pages[f"/comments/{post_id[3:]}/"] = (
            {
                "url": "https://www.reddit.com/c",
                "title": "",
                "page_text": "",
                "status": 200,
                "search_page": False,
            },
            [],
            best if post_id == first else best_thread(post_id),
        )
    tab = FakeTab(pages)
    code, out = run(["search", "q", "--with-comments"], tab)
    assert code == 0 and out["error"] is None and out["meta"]["failed"] == []
    assert len(tab.navigations) == 4 and all(
        u.endswith("?sort=confidence") for u in tab.navigations[1:]
    )
    comments = [i for i in out["items"] if i["raw"]["kind"] == "comment"]
    assert [c["raw"]["attrs"]["postid"] for c in comments] == [r["context"]["post"]["id"] for r in SEARCH["posts"][:3]]
    assert comments[0]["raw"]["attrs"]["postid"] == first


def test_human_check_is_blocked_not_empty(run):
    connection.save({}, ADDRESS, False, "reddit-chrome")
    code, out = run(["search", "q"], FakeTab({"/search/": (HUMAN_CHECK, [], None)}))
    assert code == 1 and not out["ok"] and out["items"] == []
    assert (
        out["error"]["code"] == "blocked"
        and "open it in the rsrc Chrome profile" in out["error"]["message"]
    )


def test_empty_search_for_a_block_phrase_is_no_results(run):
    connection.save({}, ADDRESS, False, "reddit-chrome")
    empty = json.loads((FIXTURES / "reddit_empty_search.json").read_text(encoding="utf-8"))
    code, out = run(["search", "access denied"], FakeTab({"/search/": (state_of(empty), [], None)}))
    assert code == 66 and out["ok"] and out["items"] == []
    assert out["meta"]["attempts"][0]["outcome"] == "no_results"


def test_stale_document_times_out_instead_of_reading_it(run, monkeypatch):
    connection.save({}, ADDRESS, False, "reddit-chrome")
    monkeypatch.setattr(reddit_chrome, "NAVIGATE_TIMEOUT", 0)
    tab = FakeTab(
        {"/search/": (state_of(SEARCH), SEARCH["posts"], None)}, new_document=False
    )
    code, out = run(["search", "q"], tab)
    assert (
        code == 1
        and out["error"]["code"] == "timeout"
        and out["items"] == []
        and tab.exited
    )
    # Positive control: the same tab with a new document reads the results.
    code, out = run(["search", "q"], search_tab())
    assert code == 0 and len(out["items"]) == 7


def test_default_backend_order(run):
    # Neither Ego nor Chrome: search asks for one, read uses the archive.
    code, out = run(["search", "q"], ego=FakeEgo(proc.Missing("ego-browser not found")))
    assert code == 2 and "rsrc reddit connect" in out["error"]["message"]
    # Chrome connected: search uses it without --backend.
    connection.save({}, ADDRESS, False, "reddit-chrome")
    code, out = run(["search", "q"], search_tab())
    assert code == 0 and out["backend"] == "reddit-chrome"
    # Ego installed wins.
    code, out = run(["search", "q"], ego=FakeEgo(printed(SEARCH)), has_ego=True)
    assert code == 0 and out["backend"] == "ego-browser"


def test_unconfigured_chrome_is_a_config_error(run):
    code, out = run(["search", "q", "--backend", "reddit-chrome"])
    assert code == 2 and out["error"] == {
        "code": "config",
        "message": "Chrome is not configured. Run rsrc reddit connect.",
    }


def test_connect_opens_reddit_login_and_saves_settings(run, monkeypatch):
    opened = {}

    def managed(environ, signin=False, url=None, backend=None):
        opened.update(signin=signin, url=url, backend=backend)
        return ADDRESS, True

    monkeypatch.setattr(connection, "managed_browser", managed)
    code, out = run(["connect"])
    assert (
        code == 0
        and out["ok"]
        and opened == {"signin": True, "url": "https://www.reddit.com/login/", "backend": "reddit-chrome"}
    )
    assert json.loads(auth.chrome_settings_path({}, "reddit-chrome").read_text(encoding="utf-8")) == {
        "backend": "reddit-chrome",
        "managed_endpoint": ADDRESS,
    }
    # X keeps its own setting: connecting Reddit leaves x search where it was.
    assert not auth.chrome_settings_path({}).exists() and auth.load_search_order({}) == ("fxtwitter",)


def test_x_connect_leaves_reddit_on_its_own_setting(run, monkeypatch):
    def no_launch(*args, **kwargs):
        raise AssertionError("must not start Chrome")

    monkeypatch.setattr(connection, "managed_browser", no_launch)
    connection.save({}, ADDRESS, False)
    assert auth.load_search_order({}) == ("x-chrome",)  # positive control: X did switch
    code, out = run(["search", "q"], ego=FakeEgo(proc.Missing("ego-browser not found")))
    assert code == 2 and "rsrc reddit connect" in out["error"]["message"]
    assert reddit.live_backend(cli.Context(environ={})) is None


def test_connect_reports_missing_chrome(run, monkeypatch):
    monkeypatch.setattr(connection, "executable", lambda: None)
    monkeypatch.setattr(connection, "active", lambda profile: None)
    code, out = run(["connect"])
    assert (
        code == 2
        and out["error"]["code"] == "config"
        and "not installed" in out["error"]["message"]
        and "rsrc reddit connect" in out["error"]["message"]
        and "rsrc x connect" not in out["error"]["message"]
    )
    assert not auth.chrome_settings_path({}, "reddit-chrome").exists()


def test_chrome_error_mid_read_is_reported(run):
    connection.save({}, ADDRESS, False, "reddit-chrome")

    class Broken(FakeTab):
        def evaluate(self, expression):
            if "function readSearch" in expression:
                raise chrome.ChromeError("Chrome could not read the requested page.")
            return super().evaluate(expression)

    tab = Broken({"/search/": (state_of(SEARCH), SEARCH["posts"], None)})
    code, out = run(["search", "q"], tab)
    assert code == 1 and out["error"]["code"] == "upstream_error" and tab.exited


def thread_pages(posts, failing=None):
    pages = {}
    for record in posts:
        post_id = record["context"]["post"]["id"]
        state = {"url": "https://www.reddit.com/c", "title": "", "page_text": "", "status": 200, "search_page": False}
        pages[f"/comments/{post_id[3:]}/"] = (failing, [], None) if post_id == failing_id(posts, failing) \
            else (state, [], best_thread(post_id))
    return pages


def failing_id(posts, failing):
    return posts[0]["context"]["post"]["id"] if failing else None


def test_batch_stopped_on_first_thread_counts_one_request(run):
    connection.save({}, ADDRESS, False, "reddit-chrome")
    pages = {"/search/": (state_of(SEARCH), SEARCH["posts"], None), **thread_pages(SEARCH["posts"][:5], HUMAN_CHECK)}
    tab = FakeTab(pages)
    code, out = run(["search", "q", "--with-comments", "5"], tab)
    assert code == 1 and out["error"]["code"] == "blocked"
    assert len(tab.navigations) == 2  # the search page and the first thread, nothing after
    search, *threads = out["meta"]["attempts"]
    assert search["outcome"] == "ok" and sum(a["requests"] for a in threads) == 1
    assert out["meta"]["notes"][-1] == "1 thread page had already been requested when Reddit stopped the batch"


def test_batch_continues_after_a_gated_community(run):
    connection.save({}, ADDRESS, False, "reddit-chrome")
    pages = {"/search/": (state_of(SEARCH), SEARCH["posts"], None), **thread_pages(SEARCH["posts"][:3])}
    first = SEARCH["posts"][0]["context"]["post"]["id"]
    # "log in to continue" can be the community's own description, not Reddit's login page.
    gated = {"url": "https://www.reddit.com/c", "title": "", "page_text": "Log in to continue", "status": 200,
             "search_page": False}
    pages[f"/comments/{first[3:]}/"] = (gated, [], {"community_gate": "r/x is private", "post": None, "comments": []})
    code, out = run(["search", "q", "--with-comments", "3"], FakeTab(pages))
    assert code == 0 and [f["code"] for f in out["meta"]["failed"]] == ["not_found"]
    assert sum(a["requests"] for a in out["meta"]["attempts"]) == 4


def test_batch_times_each_thread_from_its_own_navigation():
    ticks = iter(range(10_000))
    tab = FakeTab(thread_pages(SEARCH["posts"][:3]))
    urls = [f"https://www.reddit.com/comments/{r['context']['post']['id'][3:]}/" for r in SEARCH["posts"][:3]]
    result = reddit_chrome.batch(tab, {"urls": urls, "block_markers": [], "rate_markers": [],
                                       "attrs": {"post": [], "comment": [], "preview": True}},
                                 sleep=lambda s: None, clock=lambda: next(ticks))
    assert result["loads"] == 3 and all("page" in r for r in result["rows"])
    # Every thread takes the same number of clock reads, so per-thread times are equal;
    # timed from the start of the batch they would grow.
    assert len({r["ms"] for r in result["rows"]}) == 1
