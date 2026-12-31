"""Replay a trimmed, anonymized Arctic Shift post and comment tree through the CLI."""

import json
from pathlib import Path

import pytest

from rsrc import cli, ego, proc
from rsrc.channels import reddit, reddit_archive
from rsrc.envelope import ITEM_KEYS

FIXTURES = Path(__file__).parent / "fixtures"
POST = (FIXTURES / "reddit_archive_post.json").read_bytes()
TREE = (FIXTURES / "reddit_archive_tree.json").read_bytes()
COMMENT_TREE = (FIXTURES / "reddit_archive_comment_tree.json").read_bytes()
POST_URL = "https://www.reddit.com/r/ModSupport/comments/1641krf/"
POST_API = reddit_archive.API + "/posts/ids?ids=1641krf"
TREE_API = reddit_archive.API + "/comments/tree?link_id=1641krf&limit=200"


@pytest.fixture
def run(monkeypatch, capsys):
    def command(args, *responses, ego=False):
        urls = []
        remaining = iter(responses)

        def transport(method, url, headers, body):
            assert (method, headers, body) == ("GET", {"user-agent": "research-sources"}, None)
            urls.append(url)
            return next(remaining)

        def runner(argv, timeout):
            if args[0] == "check":
                assert argv[:3] == ["ego-browser", "nodejs", "-e"]
                raise proc.Missing("ego-browser")
            pytest.fail("Archive read must not invoke a subprocess")

        def redirect(*args):
            pytest.fail("Archive read must not resolve share links through Reddit")

        monkeypatch.setattr(reddit, "which", lambda _: "/bin/ego-browser" if ego else None)
        ctx = cli.Context(transport=transport, runner=runner, redirect=redirect, sleep=lambda _: None)
        exit_code = cli.main(args, ctx)
        assert next(remaining, None) is None
        return exit_code, json.loads(capsys.readouterr().out), urls

    return command


def response(data):
    return 200, json.dumps(data).encode()


def test_fallback_maps_existing_item_contract_and_snapshot(run, monkeypatch):
    monkeypatch.setattr(reddit_archive.time, "time", lambda: 1754346903 + 90000)
    code, out, urls = run(["reddit", "read", POST_URL], (200, POST), (200, TREE))
    assert code == 0 and out["ok"] and out["backend"] == "arctic-shift"
    assert urls == [POST_API, TREE_API]
    assert out["meta"]["attempts"][0]["requests"] == 2
    post, root, reply, removed = out["items"]
    assert all(tuple(item) == ITEM_KEYS for item in out["items"])
    assert [item["raw"]["kind"] for item in out["items"]] == ["post", "comment", "comment", "comment"]
    assert post["id"] == "t3_1641krf" and post["engagement"] == {"score": 35, "comments": 21}
    assert post["url"] == POST_URL and post["published_at"] == "2023-08-28T23:22:41Z"
    assert root["text"] == "Example parent comment." and root["author"] == "example_parent"
    assert reply["title"] is None and reply["url"] == f"{POST_URL}_/jy5yacd/"
    assert reply["raw"]["attrs"]["depth"] == "1" and reply["raw"]["attrs"]["parentid"] == root["id"]
    assert removed["text"] == "[removed]" and removed["author"] is None
    notes = " ".join(out["meta"]["notes"])
    assert "Arctic Shift archive copy" in notes and "2025-08-04T22:35:03Z (1 day old)" in notes
    assert "descending archived score" in notes
    assert "Returned 3 comments" in notes and "against 21 comments" in notes
    assert "0 returned items as deleted and 1 as removed" in notes and "raw.attrs.post-language" in notes


def test_explicit_backend_and_comment_limit_rank_by_score(run):
    tree = json.loads(TREE)
    tree["data"][1]["data"]["score"] = 10
    code, out, urls = run(["reddit", "read", "t3_1641krf", "--backend", "arctic-shift", "--comments", "1"],
                          (200, POST), response(tree), ego=True)
    assert code == 0 and urls == [POST_API, TREE_API]
    assert [item["id"] for item in out["items"]] == ["t3_1641krf", "t1_jy7o5p5"]
    assert "Returned 1 comment. The fetched tree supplied 3" in " ".join(out["meta"]["notes"])


@pytest.mark.parametrize("limit, replies", [(0, []), (3, ["t1_lq1fvs4", "t1_lq6du1s"])])
def test_archive_reads_the_linked_comment_ahead_of_replies(run, limit, replies):
    post = json.loads(POST)["data"][0]
    post.update(id="1fs5dql", subreddit="DrewGooden")
    url = "https://www.reddit.com/r/DrewGooden/comments/1fs5dql/_/lphy20c/"
    if limit:
        path = "comments/tree?link_id=1fs5dql&limit=200&parent_id=t1_lphy20c"
        comments = (200, COMMENT_TREE)
    else:
        path = "comments/ids?ids=lphy20c"
        row = json.loads(COMMENT_TREE)["data"][0]["data"]
        del row["replies"]
        comments = response({"data": [row]})
    code, out, urls = run(["reddit", "read", url, "--backend", "arctic-shift", "--comments", str(limit)],
                          response({"data": [post]}), comments, ego=True)
    assert code == 0 and out["input"]["comment_id"] == "lphy20c"
    item = out["items"][1]
    assert (item["id"], item["url"], item["raw"]["linked"]) == ("t1_lphy20c", url, True)
    assert [i["id"] for i in out["items"][2:]] == replies
    assert "Focused on comment t1_lphy20c." in out["meta"]["notes"]
    assert urls == [reddit_archive.API + "/posts/ids?ids=1fs5dql", reddit_archive.API + "/" + path]


def test_archive_empty_focused_tree_still_returns_the_verified_comment(run):
    post = json.loads(POST)["data"][0]
    post.update(id="1fs5dql", subreddit="DrewGooden")
    comment = json.loads(COMMENT_TREE)["data"][0]["data"]
    del comment["replies"]
    url = "https://www.reddit.com/r/DrewGooden/comments/1fs5dql/_/lphy20c/"
    code, out, urls = run(["reddit", "read", url, "--backend", "arctic-shift"],
                          response({"data": [post]}), response({"data": []}), response({"data": [comment]}), ego=True)
    assert code == 0 and [item["id"] for item in out["items"]] == ["t3_1fs5dql", "t1_lphy20c"]
    assert out["items"][1]["raw"]["linked"] is True
    assert "Arctic Shift returned no reply tree for the comment, so its replies are not included." in out["meta"]["notes"]
    assert urls[1:] == [reddit_archive.API + "/comments/tree?link_id=1fs5dql&limit=200&parent_id=t1_lphy20c",
                        reddit_archive.API + "/comments/ids?ids=lphy20c"]


@pytest.mark.parametrize("found, expected", [(False, "not_found"), (True, "url_mismatch")])
def test_archive_empty_focused_tree_checks_the_comment_by_id(run, found, expected):
    comment = json.loads(COMMENT_TREE)["data"][0]["data"]
    rows = [comment] if found else []
    code, out, urls = run(["reddit", "read", POST_URL + "_/lphy20c/"],
                          (200, POST), response({"data": []}), response({"data": rows}))
    assert code == 1 and out["error"]["code"] == expected
    assert "t1_lphy20c" in out["error"]["message"]
    assert urls == [POST_API, TREE_API + "&parent_id=t1_lphy20c",
                    reddit_archive.API + "/comments/ids?ids=lphy20c"]


def test_archive_tree_root_on_another_post_is_url_mismatch(run):
    code, out, urls = run(["reddit", "read", POST_URL + "_/lphy20c/"], (200, POST), (200, COMMENT_TREE))
    assert code == 1 and out["error"]["code"] == "url_mismatch" and out["items"] == []
    assert "t1_lphy20c" in out["error"]["message"] and "t3_1fs5dql" in out["error"]["message"]
    assert urls == [POST_API, TREE_API + "&parent_id=t1_lphy20c"]


def test_marked_content_never_leaks_into_raw_fields(run):
    post = json.loads(POST)
    row = post["data"][0]
    row["_meta"].update(was_deleted_later=True, removal_type="deleted")
    row["url"] = "https://example.com/secret-title"
    tree = json.loads(TREE)
    row = tree["data"][0]["data"]
    row["_meta"].update(was_deleted_later=True, removal_type="moderator")
    code, out, _ = run(["reddit", "read", POST_URL], response(post), response(tree))
    assert code == 0
    post, root, reply, _ = out["items"]
    assert post["text"] == "[deleted]" and post["title"] is None
    assert root["text"] == "[removed]" and reply["text"] == "Example reply."
    for text in ("Example post", "Example parent", "example_poster", "example_parent", "secret-title"):
        assert text not in json.dumps(out)
    assert "1 returned items as deleted and 2 as removed" in " ".join(out["meta"]["notes"])


def test_restored_comment_is_readable(run):
    tree = json.loads(TREE)
    row = tree["data"][0]["data"]
    row["_meta"].update(was_initially_deleted=True, removal_type="moderator")
    code, out, _ = run(["reddit", "read", POST_URL], (200, POST), response(tree))
    assert code == 0 and out["items"][1]["text"] == "Example parent comment."


def test_collapsed_comments_are_reported_without_fake_items(run):
    tree = json.loads(TREE)
    tree["data"].append({"kind": "more", "data": {"children": ["abcde"]}})
    code, out, _ = run(["reddit", "read", POST_URL], (200, POST), response(tree))
    assert code == 0 and len(out["items"]) == 4
    assert "collapsed parts of the tree" in " ".join(out["meta"]["notes"])


def test_only_post_uses_one_request_and_first_capture_if_needed(run):
    post = json.loads(POST)
    post["data"][0].pop("_meta")
    code, out, urls = run(["reddit", "read", "https://redd.it/1641krf", "--comments", "0"], response(post))
    assert code == 0 and urls == [POST_API] and len(out["items"]) == 1
    assert "2023-08-28T23:23:02Z" in " ".join(out["meta"]["notes"])


@pytest.mark.parametrize("args", [
    ["https://www.reddit.com/r/ModSupport/s/example"],
    [POST_URL, "--sort", "best"],
])
def test_unsupported_archive_inputs_fail_without_network(run, args):
    code, out, urls = run(["reddit", "read", *args])
    assert code == 2 and not out["ok"] and not urls


@pytest.mark.parametrize(("upstream", "error"), [
    ((200, b'{"data":[]}'), "not_found"),
    ((429, {"Retry-After": "30"}, b""), "rate_limited"),
    ((200, b"<html>security check</html>"), "blocked"),
    ((403, b"{}"), "blocked"),
    ((401, b"{}"), "auth_failed"),
    ((502, b"<html><head><title>502 Bad Gateway</title></head><body><center>cloudflare</center></body></html>"),
     "upstream_error"),
    ((503, {"cf-mitigated": "challenge"}, b"<html><title>Just a moment...</title></html>"), "blocked"),
    ((200, b"[" * 100000), "upstream_error"),
    ((302, {"Location": "https://reddit.com/"}, b""), "upstream_error"),
    ((200, b'{"data":[],"error":"Query timed out"}'), "upstream_error"),
    ((200, b'{"data":[{"id":"wrong","title":"Wrong post"}]}'), "upstream_error"),
    ((200, b'{"data":[{"id":"1641krf"}]}'), "upstream_error"),
])
def test_bad_post_responses_stop_immediately(run, upstream, error):
    code, out, urls = run(["reddit", "read", POST_URL], upstream)
    assert code == 1 and not out["ok"] and out["error"]["code"] == error
    assert out["items"] == [] and urls == [POST_API]
    assert out["meta"]["attempts"][0]["outcome"] == error


@pytest.mark.parametrize(("upstream", "error"), [
    ((429, b""), "rate_limited"),
    ((200, b'{"data":[]}'), "upstream_error"),
    ((200, b'{"data":[{"kind":"t1","data":{"id":"junk","link_id":"wrong"}}]}'), "upstream_error"),
])
def test_failed_comment_fetch_keeps_post_but_exits_nonzero(run, upstream, error):
    code, out, urls = run(["reddit", "read", POST_URL], (200, POST), upstream)
    assert code == 1 and not out["ok"] and out["error"]["code"] == error
    assert urls == [POST_API, TREE_API] and len(out["items"]) == 1


def test_archive_query_timeout_keeps_the_archives_reason(run):
    """Recorded live Dec 8 2026 for the 24,213-comment thread z1c9z: the tree query timed out."""
    code, out, _ = run(["reddit", "read", POST_URL], (200, POST),
                       (422, b'{"data":null,"error":"Timeout. Maybe slow down a bit"}'))
    assert code == 1 and out["error"]["code"] == "upstream_error" and len(out["items"]) == 1
    assert "Timeout. Maybe slow down a bit" in out["error"]["message"]


def test_zero_comment_thread_is_a_real_post_only_result(run):
    post = json.loads(POST)
    post["data"][0]["num_comments"] = 0
    code, out, urls = run(["reddit", "read", POST_URL], response(post), response({"data": []}))
    assert code == 0 and len(out["items"]) == 1 and urls == [POST_API, TREE_API]


@pytest.mark.parametrize("system,requirement", [
    ("darwin", "Reddit search requires Ego Lite or Google Chrome (rsrc reddit connect)."),
    ("linux", "Reddit search requires Google Chrome (rsrc reddit connect); Ego Lite is not available on Linux."),
])
def test_check_confirms_archive_read_when_ego_is_absent(run, monkeypatch, system, requirement):
    monkeypatch.setattr(ego, "PLATFORM", system)
    code, out, urls = run(["check", "reddit"], (200, POST), (200, TREE))
    assert code == 0 and urls == [POST_API, TREE_API] and out["meta"]["sources"] == {"reddit": "ok"}
    assert out["items"][0]["text"] == "Thread reads work through the Arctic Shift archive. " + requirement


def test_check_live_requires_ego(run):
    code, out, urls = run(["check", "reddit", "--live-reddit"])
    assert code == 2 and not urls and out["error"]["code"] == "config"


def test_reply_without_archived_parent_is_kept_with_unknown_depth(run):
    tree = json.loads(TREE)
    orphan = {"kind": "t1", "data": {"id": "jy9zzzz", "link_id": "t3_1641krf", "parent_id": "t1_jy0gone",
              "created_utc": 1693270000, "score": 7, "author": "example_orphan", "body": "Example orphan reply.",
              "replies": {"kind": "Listing", "data": {"children": [{"kind": "t1", "data": {
                  "id": "jya0000", "link_id": "t3_1641krf", "parent_id": "t1_jy9zzzz", "created_utc": 1693270100,
                  "score": 1, "author": "example_child", "body": "Example child.", "replies": ""}}]}}}}
    tree["data"].append(orphan)
    code, out, _ = run(["reddit", "read", POST_URL], (200, POST), response(tree))
    assert code == 0 and out["ok"] and len(out["items"]) == 6
    by_id = {item["id"]: item for item in out["items"]}
    assert by_id["t1_jy9zzzz"]["raw"]["attrs"]["parentid"] == "t1_jy0gone"
    assert by_id["t1_jy9zzzz"]["raw"]["attrs"]["depth"] is None and by_id["t1_jya0000"]["raw"]["attrs"]["depth"] is None
    notes = " ".join(out["meta"]["notes"])
    assert "1 reply whose parent comment is not in it" in notes and "raw.attrs.depth" in notes


def test_top_level_comment_from_another_thread_is_still_refused(run):
    tree = json.loads(TREE)
    tree["data"][0]["data"]["parent_id"] = "t3_other"
    code, out, _ = run(["reddit", "read", POST_URL], (200, POST), response(tree))
    assert code == 1 and out["error"]["code"] == "upstream_error"


def test_network_failure_keeps_its_own_code(run, monkeypatch):
    from rsrc import http

    def down(client, *args, **kwargs):
        raise http.NetworkError("could not reach arctic-shift.photon-reddit.com")
    monkeypatch.setattr(http.Client, "request_with_headers", down)
    code, out, _ = run(["reddit", "read", POST_URL])
    assert code == 1 and out["error"]["code"] == "network_error"


def test_notes_cover_only_returned_items_and_text_keeps_indentation(run):
    tree = json.loads(TREE)
    tree["data"][0]["data"]["body"] = "    indented code\nplain line\n"
    tree["data"][0]["data"]["score"] = 99
    code, out, _ = run(["reddit", "read", POST_URL, "--comments", "1"], (200, POST), response(tree))
    assert code == 0 and len(out["items"]) == 2
    assert out["items"][1]["text"] == "    indented code\nplain line"
    notes = out["meta"]["notes"]
    assert "Returned 1 comment. The fetched tree supplied 3 comment records against 21" in " ".join(notes)
    # The unreturned removed comment has no author; the returned one does.
    assert not any("comment records have null values for author" in note for note in notes)


def test_empty_more_marker_and_reddit_tombstone(run):
    tree = json.loads(TREE)
    tree["data"][0]["data"]["body"] = "[ Removed by Reddit ]"
    tree["data"].append({"kind": "more", "data": {"children": [], "parent_id": "t3_1641krf"}})
    code, out, _ = run(["reddit", "read", POST_URL], (200, POST), response(tree))
    assert code == 0 and len(out["items"]) == 4
    tombstone = next(item for item in out["items"] if item["id"] == "t1_jy5va23")
    assert tombstone["text"] == "[removed]" and tombstone["author"] is None
    assert "collapsed parts of the tree" in " ".join(out["meta"]["notes"])


def test_archive_post_shows_its_gallery_images_above_the_body(run):
    post = json.loads(POST)
    row = post["data"][0]
    row.update(is_gallery=True, is_self=False, url="https://www.reddit.com/gallery/1641krf",
               gallery_data={"items": [{"media_id": "a1"}, {"media_id": "b2"}, {"media_id": "gone"}]},
               media_metadata={"a1": {"s": {"u": "https://preview.redd.it/a1.png?width=10&amp;s=x"}},
                               "b2": {"s": {"gif": "https://i.redd.it/b2.gif"}}})
    code, out, _ = run(["reddit", "read", POST_URL, "--comments", "0"], response(post))
    text = out["items"][0]["text"]
    assert code == 0 and text.startswith(
        "![image](https://preview.redd.it/a1.png?width=10&s=x)\n\n![image](https://i.redd.it/b2.gif)\n\n[image]\n\n")
    assert text.endswith(row["selftext"].strip())


@pytest.mark.parametrize("hint, url, shown", [
    ("link", "https://arxiv.org/abs/2509.24372", "[link](https://arxiv.org/abs/2509.24372)"),
    ("image", "https://i.redd.it/x.jpeg", "![image](https://i.redd.it/x.jpeg)"),
    ("hosted:video", "https://v.redd.it/abc", "[video](https://v.redd.it/abc)"),
])
def test_archive_post_shows_its_link_image_or_video(run, hint, url, shown):
    post = json.loads(POST)
    post["data"][0].update(post_hint=hint, url=url, is_self=False)
    code, out, _ = run(["reddit", "read", POST_URL, "--comments", "0"], response(post))
    assert code == 0 and out["items"][0]["text"].startswith(shown + "\n\n")


def test_archive_gallery_keeps_slide_captions_links_and_videos():
    gallery = [{"url": "https://i.redd.it/a.png", "caption": "Before", "link": "https://example.com/a_(1)"},
               {"url": "https://v.redd.it/b.mp4?x=1", "caption": None, "link": None}]
    assert reddit_archive.post_media(None, "https://www.reddit.com/gallery/1", gallery, "") == (
        "![image](https://i.redd.it/a.png)\nBefore\n[link](<https://example.com/a_(1)>)\n\n"
        "[video](https://v.redd.it/b.mp4?x=1)")


def test_a_post_without_a_known_permalink_still_shows_its_link():
    assert reddit_archive.post_media("link", "https://arxiv.org/abs/1", None, "") == "[link](https://arxiv.org/abs/1)"
    assert reddit_archive.post_media("link", "https://www.reddit.com/r/a/comments/1/x/", None,
                                     "https://reddit.com/r/a/comments/1/x") == ""


def test_archive_native_video_without_a_hint_is_a_video(run):
    post = json.loads(POST)
    post["data"][0].update(post_hint=None, is_self=False, is_video=True, url="https://v.redd.it/abc")
    code, out, _ = run(["reddit", "read", POST_URL, "--comments", "0"], response(post))
    assert code == 0 and out["items"][0]["text"].startswith("[video](https://v.redd.it/abc)\n\n")


def test_brief_preserves_archive_reply_links(run):
    code, out, _ = run(["reddit", "read", POST_URL, "--brief"], (200, POST), (200, TREE))
    post, parent, reply = out["items"][:3]
    assert code == 0 and reply["raw"]["depth"] == "1"
    assert reply["raw"]["parent_id"] == parent["id"] and reply["raw"]["post_id"] == post["id"]


def test_archive_text_is_not_html_escaped(run):
    post, tree = json.loads(POST), json.loads(TREE)
    post["data"][0].update(title="Q&amp;A", selftext="if a &lt; b &amp;&amp; c")
    tree["data"][0]["data"]["body"] = "&gt; quoted line\n\nAT&amp;T, ?a=1&amp;copy=2"
    tree["data"][1]["data"]["body"] = "Not encoded: <b> is written &lt;b&gt;"
    code, out, _ = run(["reddit", "read", "1641krf", "--backend", "arctic-shift"], response(post), response(tree))
    assert code == 0 and (out["items"][0]["title"], out["items"][0]["text"]) == ("Q&A", "if a < b && c")
    post["data"][0]["selftext"] = "Not encoded: AT&T is written AT&amp;T"
    _, plain, _ = run(["reddit", "read", "1641krf", "--backend", "arctic-shift"], response(post), response(tree))
    assert plain["items"][0]["text"] == "Not encoded: AT&T is written AT&amp;T"
    assert {item["text"] for item in out["items"][1:]} >= {
        "> quoted line\n\nAT&T, ?a=1&copy=2", "Not encoded: <b> is written &lt;b&gt;"}
