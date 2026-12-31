import json
from pathlib import Path

import pytest

from rsrc import cli, proc

FIXTURE = Path(__file__).parent / "fixtures" / "rednote.json"
ID = "6b153a6700000000150256bc"
VIDEO = "6aeae003000000001503cae8"
URL = f"https://www.rednote.com/explore/{ID}?xsec_token=FIXTURE_TOKEN%3D&xsec_source=pc_search"
SEARCH = ["search", "claude code"]
READ = ["read", URL]


@pytest.fixture
def page():
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def answer(key):
        return {"status": 200, "body": recorded[key]}

    return {"status": 200, "signed_in": True, "url": "https://www.rednote.com/explore", "requests": 3,
            "search": [answer("search_page1"), answer("search_page2")], "feed": answer("feed_image_note"),
            "comments": [answer("comments_page1"), answer("comments_page2_empty")]}


@pytest.fixture
def run(capsys, page):
    def invoke(argv, expected=0):
        calls = []

        def runner(cmd, timeout):
            assert cmd[:3] == ["ego-browser", "nodejs", "-e"]
            calls.append(json.loads(cmd[3].splitlines()[0].removeprefix("const INPUT = ").removesuffix(";")))
            return proc.Result(0, "", "RSRC_REDNOTE " + json.dumps(page))

        code = cli.main(["rednote", *argv], cli.Context(environ={}, runner=runner))
        out = json.loads(capsys.readouterr().out)
        assert code == expected, out["error"]
        assert out["ok"] == (expected in (0, 66))
        if expected == 2:
            assert not calls and out["error"]["code"] == "usage"
        else:
            assert len(calls) == 1 and calls[0]["pace_ms"] >= 2000
            if expected == 1:
                assert out["meta"]["attempts"][0]["outcome"] == out["error"]["code"]
                assert "internal error" not in out["error"]["message"]
        return out, next(iter(calls), None)

    return invoke


def test_search(run, page):
    out, request = run(SEARCH)
    assert request["limit"] == 20 and request["query"] == "claude code"
    video, note, other = out["items"]
    assert video["id"] == VIDEO and video["raw"]["type"] == "video"
    assert note["title"].startswith("Claude Code 装了3次") and note["author"] == "俞见"
    assert note["url"] == URL and note["published_at"] == "2026-12-06T10:35:19Z"
    assert note["text"] is None and note["source"] == "rednote"
    assert note["engagement"] == {"likes": 45, "saves": 32, "comments": 17, "shares": 1}
    assert other["author"] == "筱雨"
    page["url"] = "https://www.xiaohongshu.com/search_result"
    out, _ = run([*SEARCH, "--since", "2026-12-06", "--limit", "1"])
    assert [x["id"] for x in out["items"]] == [ID]
    assert out["items"][0]["url"].startswith("https://www.xiaohongshu.com/")
    assert "--since" in out["meta"]["notes"][0]
    assert run([*SEARCH, "--limit", "1"])[0]["items"] == [dict(video, url=video["url"].replace("rednote", "xiaohongshu"))]


def test_search_tells_the_page_since(run):
    assert run([*SEARCH, "--since", "2026-12-06"])[1]["since"] == 1796515200  # 2026-12-06T00:00:00Z
    assert run(SEARCH)[1]["since"] is None


@pytest.mark.parametrize("kind", ["hot_query", "rec_query"])
@pytest.mark.parametrize("place", [0, 1])
def test_search_skips_rows_of_suggested_searches(run, page, kind, place):
    whole = run(SEARCH)[0]["items"]
    page["search"][0]["body"]["data"]["items"].insert(place, {"id": "suggestions", "model_type": kind})
    assert run(SEARCH)[0]["items"] == whole


def test_outage_is_not_a_changed_page(run, page):
    page["search"], page["failures"] = [], [{"kind": "search", "status": 502, "body": {}}]
    error = run(SEARCH, 1)[0]["error"]
    assert error["code"] == "upstream_error" and "HTTP 502" in error["message"]
    assert "may have changed" not in error["message"]


@pytest.mark.parametrize("sort,label,tag", [("general", "综合", None), ("latest", "最新", "time_descending"),
                                            ("likes", "最多点赞", None), ("comments", "最多评论", None),
                                            ("saves", "最多收藏", None)])
def test_sort(run, page, sort, label, tag):
    page["search"][0]["tag"] = tag or "observed"
    out, request = run([*SEARCH, "--limit", "40", "--sort", sort])
    assert (request["sort"], request["label"], request["tag"]) == (sort, label, tag)
    assert out["items"][0]["raw"]["sort_tag"] == (tag or "observed")


@pytest.mark.parametrize("value,expected", [("253", 253), ("1.2万", 12000), ("10万+", 100000), ("1千+", 1000),
                                             ("1.5w", 15000), ("2k", 2000), ("", None), ("赞", None)])
def test_counts(run, page, value, expected):
    page["search"][0]["body"]["data"]["items"][0]["note_card"]["interact_info"]["liked_count"] = value
    item = run(SEARCH)[0]["items"][0]
    assert item["engagement"]["likes"] == expected
    if not value.isdecimal():
        assert item["raw"]["counts"]["likes"] == value


def test_read(run):
    out, request = run(READ)
    assert request["id"] == ID and request["token"] == "FIXTURE_TOKEN=" and request["comments"] == 20
    note, first, second = out["items"]
    assert note["text"].startswith("给电脑装") and note["title"].startswith("Claude Code 装了")
    assert note["raw"]["translation"]["title_trans"].startswith("Took me 3 tries")
    assert note["raw"]["media"] == ["https://example.invalid/image.jpg"] and note["engagement"]["shares"] == 1
    assert note["published_at"] == "2026-12-06T10:35:19Z"
    assert first["author"] == "想想风吧" and first["url"] == second["url"] == URL
    assert first["text"].startswith("官网") and first["engagement"]["likes"] == 0
    assert first["raw"]["translation"].startswith("Actually") and first["raw"]["reply_count"] == 1
    reply, = first["raw"]["replies"]
    assert reply["raw"]["is_author"] and reply["raw"]["target_comment"] == first["id"]
    assert reply["author"] == note["author"] and reply["text"].startswith("是的")
    assert run([*READ, "--comments", "1"])[0]["items"] == [note, first]


def test_video_and_mismatch(run, page):
    page["feed"]["body"] = json.loads(FIXTURE.read_text(encoding="utf-8"))["feed_video_note"]
    out, _ = run(READ, 1)
    assert not out["items"] and out["error"]["code"] == "url_mismatch"
    out, _ = run(["read", URL.replace(ID, VIDEO), "--comments", "0"])
    video, = out["items"]
    assert video["raw"]["type"] == "video" and video["text"] == "#AI工具[话题]#"


@pytest.mark.parametrize("host,path", [("rednote.com", "search_result"), ("xiaohongshu.com", "discovery/item"),
                                        ("www.xiaohongshu.com", "explore")])
def test_note_urls(run, host, path):
    assert run(["read", URL.replace("www.rednote.com/explore", f"{host}/{path}")])[1]["id"] == ID


@pytest.mark.parametrize("url", [ID, "https://xhslink.com/a/foo", URL.split("?")[0], URL.replace("FIXTURE_TOKEN%3D", ""),
                                 URL.replace(ID, "123"), URL.replace("www.rednote.com", "rednote.com.example"),
                                 URL.replace("explore", "profile"), URL.replace("https", "ftp"), "https://["])
def test_usage_url(run, url):
    assert "rsrc rednote search" in run(["read", url], 2)[0]["error"]["message"]


@pytest.mark.parametrize("args", [[*SEARCH, "--limit", "0"], [*SEARCH, "--limit", "41"], ["search", "  "],
                                  [*READ, "--comments", "51"], [*READ, "--comments", "-1"], [*SEARCH, "--sort", "bad"]])
def test_usage(run, args):
    run(args, 2)


@pytest.mark.parametrize("state,error", [({"signed_in": False}, "auth_failed"), ({"signed_in": None}, "upstream_error"),
                                         ({"blocked": True}, "blocked"), ({"status": 429}, "blocked"),
                                         ({"search": []}, "upstream_error"), ({"stalled": True}, "upstream_error"),
                                         ({"interrupted": True}, "network_error")])
def test_page_failure(run, page, state, error):
    page.update(state)
    assert run(SEARCH, 1)[0]["error"]["code"] == error


@pytest.mark.parametrize("path", ["error", "captcha"])
def test_challenge(run, page, path):
    page["url"] += f"/website-login/{path}?error_code=300011"
    error = run(READ, 1)[0]["error"]
    assert error["code"] == "blocked" and "300011" in error["message"]


@pytest.mark.parametrize("status", [403, 429, 461, 471])
def test_refused(run, page, status):
    page["comments"][0] = {"status": status}
    assert run(READ, 1)[0]["error"]["code"] == "blocked"


@pytest.mark.parametrize("code,error", [(c, "auth_failed") for c in (-100, -101, -104)] +
                         [(c, "blocked") for c in (300011, 300012, 300013, 300015)] +
                         [(c, "not_found") for c in (-510000, -510001)] + [(999, "upstream_error")])
def test_api_error(run, page, code, error):
    page["feed"]["body"] = {"code": code, "msg": "example"}
    result = run(READ, 1)[0]["error"]
    assert result["code"] == error
    if code == 999:
        assert "999" in result["message"] and "example" in result["message"]


@pytest.mark.parametrize("body", [None, {}, {"data": {"items": []}}, {"code": 0, "data": {}},
                                  {"code": 0, "data": {"items": [{}], "has_more": False}}])
def test_unreadable(run, page, body):
    page["search"][0]["body"] = body
    assert run(SEARCH, 1)[0]["error"]["code"] == "upstream_error"


def test_missing_note_and_comments(run, page):
    page["comments"] = []
    assert run(READ, 1)[0]["error"]["code"] == "upstream_error"
    page["feed"]["body"]["data"]["items"] = []
    assert run(READ, 1)[0]["error"]["code"] == "not_found"
    page["feed"] = None
    assert "page may have changed" in run(READ, 1)[0]["error"]["message"]


def test_comment_cap(run, page):
    page["comments"] = page["comments"][:1] * 6
    out, _ = run([*READ, "--comments", "50"])
    assert out["meta"]["truncated"] == "request_cap" and len(out["items"]) == 3


def test_captured_api_failures_before_results(run, page):
    page["search"] = []
    page["failures"] = [{"kind": "login", "status": 200, "body": {"code": 0, "data": {"guest": True}}}]
    assert run(SEARCH, 1)[0]["error"]["code"] == "auth_failed"
    page["failures"].append({"kind": "search", "status": 200, "body": {"code": 300012}})
    assert run(SEARCH, 1)[0]["error"]["code"] == "blocked"


def test_timeout_survives_missing_cleanup_script(capsys, monkeypatch, tmp_path):
    from rsrc.channels import ego_page

    monkeypatch.setattr(ego_page, "CLEANUP", tmp_path / "missing.js")

    def timeout(cmd, seconds):
        raise proc.Timeout("timed out")

    assert cli.main(["rednote", *SEARCH], cli.Context(environ={}, runner=timeout)) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "timeout"


def test_block_keeps_earlier_comments(run, page):
    page["blocked"] = True
    page["status"] = 429
    page["comments"].pop()
    out, _ = run(READ, 1)
    assert out["error"]["code"] == "blocked"
    assert [x["raw"]["kind"] for x in out["items"]] == ["note", "comment", "comment"]


def test_limit_skips_unused_rows_and_reports_search_cap(run, page):
    assert run([*SEARCH, "--limit", "40"])[0]["meta"]["truncated"] == "request_cap"
    page["search"][0]["body"]["data"]["items"][1] = None
    page["comments"][0]["body"]["data"]["comments"][1] = None
    assert len(run([*SEARCH, "--limit", "1"])[0]["items"]) == 1
    assert len(run([*READ, "--comments", "1"])[0]["items"]) == 2


def test_redirect_after_login(run, page):
    page.update(origin="https://www.rednote.com", url="https://example.invalid/")
    assert run(SEARCH, 1)[0]["error"]["code"] == "upstream_error"


@pytest.mark.parametrize("key", ["image_list", "show_tags", "sub_comments"])
def test_malformed_optional_list(run, page, key):
    if key == "image_list":
        page["feed"]["body"]["data"]["items"][0]["note_card"][key] = True
    else:
        page["comments"][0]["body"]["data"]["comments"][0][key] = True
    assert run(READ, 1)[0]["error"]["code"] == "upstream_error"


def test_read_hint_requires_the_full_url(run, page):
    out, _ = run([*SEARCH, "--limit", "1", "--fields", "id,title"])
    assert "help" not in out["meta"]
    out, _ = run([*SEARCH, "--limit", "1", "--fields", "url,title"])
    assert out["meta"]["help"] == ['rsrc rednote read "<url>"']


def test_brief_keeps_inline_replies(run):
    whole, _ = run(READ)
    brief, _ = run([*READ, "--brief"])
    replies = [[reply["text"] for reply in item["raw"].get("replies", [])] for item in whole["items"]]
    assert any(replies)
    assert [[reply["text"] for reply in item["raw"].get("replies", [])] for item in brief["items"]] == replies
    reply = next(item["raw"]["replies"][0] for item in brief["items"] if item["raw"].get("replies"))
    assert reply["author"] and reply["raw"] == {"kind": "reply"} and "url" not in reply
