import copy
import json
from pathlib import Path

import pytest

from rsrc import cli, http, proc
from rsrc.channels import tiktok

FIX = Path(__file__).parent / "fixtures"
RECORDED = json.loads((FIX / "tiktok.json").read_text(encoding="utf-8"))
CAPTION = (FIX / "tiktok_caption.vtt").read_bytes()
VIDEO_ID = "7706642712296000781"
VIDEO_URL = f"https://www.tiktok.com/@creator1/video/{VIDEO_ID}"
SIGNED_IN = {"status": 200, "blocked": False, "signed_in": True, "account_status": 200, "requests": 3}


def ok(body):
    return {"status": 200, "body": copy.deepcopy(body), "blocked": False}


def search_page(*answers, **state):
    return {**SIGNED_IN, "search": list(answers or [ok(RECORDED["search"])]), **state}


def read_page(detail=None, comments=None, **state):
    return {**SIGNED_IN, "detail": detail or ok(RECORDED["detail"]),
            "comments": [ok(c) for c in RECORDED["comments"]] if comments is None else comments, **state}


@pytest.fixture
def rsrc(capsys):
    def run(argv, page=None, caption=(200, CAPTION), browser_error=None):
        calls = []

        def runner(argv, timeout, **kwargs):
            assert argv[:3] == ["ego-browser", "nodejs", "-e"]
            inputs = json.loads(argv[3].splitlines()[0].removeprefix("const INPUT = ").removesuffix(";"))
            if "listTaskSpaces()" in argv[3]:
                calls.append(("cleanup", inputs["space"]))
                return proc.Result(0, "", "")
            calls.append(("ego", inputs))
            if browser_error:
                raise browser_error
            return proc.Result(0, "", "noise\nRSRC_TIKTOK " + json.dumps(page) + "\n")

        def transport(method, url, headers, body):
            calls.append(("caption", url))
            return caption

        code = cli.main(["tiktok", *argv], cli.Context(environ={}, runner=runner, transport=transport))
        return code, json.loads(capsys.readouterr().out), calls

    return run


@pytest.mark.parametrize("value, expected", [
    (VIDEO_ID, VIDEO_ID),
    (VIDEO_URL, VIDEO_ID),
    (VIDEO_URL + "/", VIDEO_ID),
    (VIDEO_URL + "?is_from_webapp=1&sender_device=pc", VIDEO_ID),
    (f"https://tiktok.com/@a.b_c/video/{VIDEO_ID}", VIDEO_ID),
    (f"https://m.tiktok.com/v/{VIDEO_ID}.html", VIDEO_ID),
    (f"  {VIDEO_URL}  ", VIDEO_ID),
])
def test_read_accepts_a_video_url_or_id(value, expected):
    assert tiktok.parse_video(value) == (expected, None)


@pytest.mark.parametrize("value", [
    "https://vm.tiktok.com/ZMabc123/", "https://vt.tiktok.com/ZSabc123/", "https://www.tiktok.com/t/ZTabc123/",
])
def test_short_links_are_refused_without_a_request(rsrc, value):
    code, out, calls = rsrc(["read", value])
    assert code == 2 and out["error"]["code"] == "usage"
    assert "open it in a browser and pass the full" in out["error"]["message"]
    assert calls == []


@pytest.mark.parametrize("value", [
    "https://www.tiktok.com/@creator1", f"https://www.youtube.com/watch?v={VIDEO_ID}", "123",
    f"https://www.tiktok.com/@creator1/photo/{VIDEO_ID}", f"ftp://www.tiktok.com/@a/video/{VIDEO_ID}", "",
])
def test_other_addresses_are_usage_errors(rsrc, value):
    code, out, calls = rsrc(["read", value])
    assert code == 2 and out["error"]["code"] == "usage" and calls == []


def test_search_drops_ads_and_maps_each_video(rsrc):
    code, out, calls = rsrc(["search", "claude code"], search_page(stalled=True))
    assert code == 0 and out["ok"] and out["backend"] == "ego-browser"
    [(_, inputs)] = calls
    assert inputs["action"] == "search" and inputs["url"] == "https://www.tiktok.com/search/video?q=claude+code"
    assert (inputs["limit"], inputs["max_pages"], inputs["pace_ms"]) == (12, 3, 1500)
    assert [i["id"] for i in out["items"]] == ["7627875864797056273", VIDEO_ID, "7694052432443165983"]
    video = out["items"][1]
    assert video["url"] == VIDEO_URL and video["author"] == "creator1" and video["source"] == "tiktok"
    assert video["published_at"] == "2026-11-10T20:30:07Z"
    assert video["text"].startswith("Claude Code god mode")
    assert video["engagement"] == {"views": 262400, "likes": 16400, "comments": 173, "shares": 2950, "saves": 16277}
    assert video["raw"] == {"kind": "video", "nickname": video["raw"]["nickname"], "verified": False,
                            "duration": 32, "language": "en", "captions": True}
    assert out["meta"]["notes"] == ["3 of --limit 12: TikTok loaded no more results after a scroll"]


def test_search_since_drops_older_videos_with_a_note(rsrc):
    code, out, _ = rsrc(["search", "claude", "--since", "2026-10-01"], search_page())
    assert code == 0
    assert [i["id"] for i in out["items"]] == [VIDEO_ID, "7694052432443165983"]
    assert out["input"]["since"] == "2026-10-01"
    assert "1 video(s) published before --since dropped" in out["meta"]["notes"]


def test_search_limit_caps_the_videos(rsrc):
    code, out, calls = rsrc(["search", "claude", "--limit", "2"], search_page())
    assert code == 0 and len(out["items"]) == 2 and calls[0][1]["limit"] == 2
    assert out["meta"]["notes"] == []


def test_search_tells_the_page_since_and_marks_a_cut_short_window(rsrc):
    pages = [ok(page_of(f"7{n}00000000000000000", 1)) for n in range(3)]
    code, out, calls = rsrc(["search", "claude", "--since", "2026-12-25"], search_page(*pages))
    assert calls[0][1]["since"] == 1798156800  # 2026-12-25T00:00:00Z
    assert code == 66 and out["items"] == [] and out["meta"]["truncated"] == "request_cap"
    assert "0 of --limit 12: stopped after 3 result pages" in out["meta"]["notes"]

    # The same holds when no video was old, only too few came.
    code, out, _ = rsrc(["search", "claude", "--since", "2026-01-01"], search_page(*pages))
    assert len(out["items"]) == 9 and out["meta"]["truncated"] == "request_cap"
    assert rsrc(["search", "claude"], search_page(*pages))[1]["meta"]["truncated"] is None

    # With nothing left to read, the empty window is the whole answer.
    code, out, _ = rsrc(["search", "claude", "--since", "2026-12-25"], search_page(ok(page_of("7000000000000000000", 0))))
    assert code == 66 and out["meta"]["truncated"] is None


@pytest.mark.parametrize("limit", ["0", "37"])
def test_search_limit_range(rsrc, limit):
    code, out, calls = rsrc(["search", "claude", "--limit", limit])
    assert code == 2 and out["error"]["code"] == "usage" and calls == []


def page_of(first_id, has_more):
    body = copy.deepcopy(RECORDED["search"])
    for offset, item in enumerate(body["item_list"]):
        item["id"] = str(int(first_id) + offset)
    body["has_more"] = has_more
    return body


def test_search_reads_every_result_page_and_says_why_it_stopped(rsrc):
    pages = [ok(page_of("7000000000000000000", 1)), ok(page_of("7100000000000000000", 0))]
    code, out, _ = rsrc(["search", "claude"], search_page(*pages))
    assert code == 0 and len(out["items"]) == 6
    assert out["meta"]["notes"] == ["6 of --limit 12: TikTok has no more results"]

    pages = [ok(page_of(f"7{n}00000000000000000", 1)) for n in range(3)]
    code, out, _ = rsrc(["search", "claude"], search_page(*pages))
    assert out["meta"]["notes"] == ["9 of --limit 12: stopped after 3 result pages"]


@pytest.mark.parametrize("second, code", [
    ({"status": 200, "body": page_of("7100000000000000000", 1), "blocked": True}, "blocked"),
    ({"status": 429, "body": None, "blocked": False}, "rate_limited"),
    ({"status": 200, "body": {"status_code": 0, "has_more": 1}, "blocked": False}, "upstream_error"),
])
def test_search_stops_at_a_refused_page_and_keeps_earlier_videos(rsrc, second, code):
    exit_code, out, _ = rsrc(["search", "claude"], search_page(ok(page_of("7000000000000000000", 1)), second))
    assert exit_code == 1 and out["error"]["code"] == code
    assert [i["id"] for i in out["items"]] == ["7000000000000000001", "7000000000000000002", "7000000000000000003"]
    assert out["meta"]["attempts"][0]["outcome"] == code


def test_a_search_with_no_results_is_empty(rsrc):
    code, out, _ = rsrc(["search", "zzqx"], search_page(ok({"status_code": 0, "has_more": 0, "cursor": 0})))
    assert code == 66 and out["ok"] and out["items"] == []


def test_a_search_page_that_sent_no_search_request_fails(rsrc):
    code, out, _ = rsrc(["search", "claude"], {**SIGNED_IN, "search": []})
    assert code == 1 and out["error"]["code"] == "upstream_error"
    assert "sent no search request" in out["error"]["message"]


def test_results_without_ids_fail_instead_of_reading_empty(rsrc):
    body = {"status_code": 0, "has_more": 0, "item_list": [{"isAd": False, "desc": "no id"}]}
    code, out, _ = rsrc(["search", "claude"], search_page(ok(body)))
    assert code == 1 and out["error"]["code"] == "upstream_error"


def test_read_returns_the_video_then_its_top_level_comments(rsrc):
    code, out, calls = rsrc(["read", VIDEO_URL + "?is_from_webapp=1"], read_page())
    assert code == 0 and out["ok"]
    ego = calls[0][1]
    assert (ego["action"], ego["id"], ego["comments"], ego["comment_requests"]) == ("read", VIDEO_ID, 20, 2)
    assert calls[1] == ("caption", f"https://example.invalid/caption/{VIDEO_ID}-0.vtt")
    video, *comments = out["items"]
    assert video["id"] == VIDEO_ID and video["url"] == VIDEO_URL
    assert video["published_at"] == "2026-11-10T20:30:07Z" and video["engagement"]["saves"] == 16277
    rows = [row for page in RECORDED["comments"] for row in page["comments"]]
    assert [c["id"] for c in comments] == [row["cid"] for row in rows]
    first = comments[0]
    assert first["author"] == "commenter1" and first["url"] == VIDEO_URL
    assert first["text"].startswith("Vibe coders") and first["engagement"] == {"likes": 426}
    assert first["published_at"] == "2026-11-11T03:13:10Z"
    assert first["raw"] == {"kind": "comment", "video_id": VIDEO_ID, "nickname": first["raw"]["nickname"],
                            "reply_count": 6}
    replies = {r["cid"] for row in rows for r in row.get("reply_comment") or []}
    assert replies and not replies & {c["id"] for c in comments}
    assert out["meta"]["notes"] == ["6 of --comments 20: TikTok listed no more top-level comments"]
    assert [(a["backend"], a["outcome"]) for a in out["meta"]["attempts"]] == [
        ("ego-browser", "ok"), ("tiktok-caption", "ok")]


def test_read_transcript_follows_the_caption_file(rsrc):
    code, out, _ = rsrc(["read", VIDEO_ID], read_page())
    transcript = out["items"][0]["raw"]["transcript"]
    assert transcript == {"status": "ok", "source": "tiktok-asr", "language": "eng-US", "track": "eng-US",
                          "words": 16, "truncated": False, "text": transcript["text"]}
    assert transcript["text"].startswith("[00:00] Claude Code god mode")
    assert "[00:31] Full guide in the description." in transcript["text"]

    code, out, _ = rsrc(["read", VIDEO_ID, "--words", "5"], read_page())
    transcript = out["items"][0]["raw"]["transcript"]
    assert (transcript["status"], transcript["words"], transcript["truncated"]) == ("partial", 5, True)
    assert transcript["text"] == "[00:00] Claude Code god mode, Opus"
    assert "transcript cut to 5 of 16 words (--words)" in out["meta"]["notes"]


def test_a_video_without_captions_makes_no_caption_request(rsrc):
    detail = copy.deepcopy(RECORDED["detail"])
    detail["itemInfo"]["itemStruct"]["video"]["subtitleInfos"] = []
    code, out, calls = rsrc(["read", VIDEO_ID], read_page(ok(detail)))
    assert code == 0 and out["items"][0]["raw"]["transcript"]["status"] == "no_captions"
    assert out["items"][0]["raw"]["captions"] is False
    assert [c for c in calls if c[0] == "caption"] == []
    assert "no transcript: no_captions" in out["meta"]["notes"]


@pytest.mark.parametrize("caption, status, outcome", [
    ((403, b"denied"), "caption_refused", "blocked"),
    ((429, b""), "caption_refused", "rate_limited"),
    ((404, b""), "caption_fetch_failed", "upstream_error"),
    ((200, b"<html>"), "invalid_caption_file", "ok"),
    ((200, b"WEBVTT\n\n"), "transcript_empty", "ok"),
    ((200, b"WEBVTT\n\n" + b"x" * tiktok.MAX_CAPTION), "caption_too_large", "ok"),
])
def test_a_refused_caption_file_leaves_the_read_intact(rsrc, caption, status, outcome):
    code, out, _ = rsrc(["read", VIDEO_ID], read_page(), caption=caption)
    assert code == 0 and out["ok"] and len(out["items"]) == 7
    assert out["items"][0]["raw"]["transcript"]["status"] == status
    assert out["items"][0]["raw"]["transcript"]["text"] is None
    assert out["meta"]["attempts"][-1]["outcome"] == outcome
    assert any(note.startswith(f"no transcript: {status}") for note in out["meta"]["notes"])


@pytest.mark.parametrize("failure, outcome", [
    (ValueError("Invalid IPv6 URL"), "upstream_error"),
    (http.DecodeError("Unreadable or oversized compressed response"), "upstream_error"),
    (OSError("connection reset"), "network_error"),
], ids=["bad address", "corrupt gzip", "no answer"])
def test_a_failed_caption_request_leaves_the_read_intact(capsys, failure, outcome):
    def runner(argv, timeout, **kwargs):
        return proc.Result(0, "", "RSRC_TIKTOK " + json.dumps(read_page()))

    def transport(method, url, headers, body):
        raise failure

    code = cli.main(["tiktok", "read", VIDEO_ID], cli.Context(environ={}, runner=runner, transport=transport))
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and len(out["items"]) == 7
    assert out["items"][0]["raw"]["transcript"]["status"] == "caption_fetch_failed"
    assert out["meta"]["attempts"][-1]["outcome"] == outcome


def test_the_caption_request_is_one_hop_and_reads_no_more_than_the_limit(capsys, monkeypatch):
    sent = []

    def single_hop_response(method, url, headers, body, *, limit=None):
        sent.append((url, limit))
        if url.endswith("redirect"):
            return 302, {"Location": "https://example.invalid/elsewhere.vtt"}, b""
        return 200, {}, CAPTION

    monkeypatch.setattr(http, "single_hop_response", single_hop_response)
    runner = lambda argv, timeout, **kw: proc.Result(0, "", "RSRC_TIKTOK " + json.dumps(read_page()))
    code = cli.main(["tiktok", "read", VIDEO_ID], cli.Context(environ={}, runner=runner))
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["items"][0]["raw"]["transcript"]["status"] == "ok"
    assert sent == [(f"https://example.invalid/caption/{VIDEO_ID}-0.vtt", tiktok.MAX_CAPTION + 1)]

    detail = copy.deepcopy(RECORDED["detail"])
    detail["itemInfo"]["itemStruct"]["video"]["subtitleInfos"][0]["Url"] = "https://example.invalid/redirect"
    runner = lambda argv, timeout, **kw: proc.Result(0, "", "RSRC_TIKTOK " + json.dumps(read_page(ok(detail))))
    code = cli.main(["tiktok", "read", VIDEO_ID], cli.Context(environ={}, runner=runner))
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["items"][0]["raw"]["transcript"]["status"] == "caption_fetch_failed"
    assert len(sent) == 2 and out["meta"]["attempts"][-1]["requests"] == 1
    assert "no transcript: caption_fetch_failed (HTTP 302)" in out["meta"]["notes"]


def test_read_prefers_the_speech_track_in_the_videos_language():
    record = {"textLanguage": "es", "video": {"subtitleInfos": [
        {"LanguageCodeName": "eng-US", "Source": "MT", "Url": "https://example.invalid/1.vtt"},
        {"LanguageCodeName": "eng-US", "Source": "ASR", "Url": "https://example.invalid/2.vtt"},
        {"LanguageCodeName": "esp-ES", "Source": "ASR", "Url": "https://example.invalid/3.vtt"},
    ]}}
    assert tiktok.caption_track(record)["Url"].endswith("/3.vtt")
    record["textLanguage"] = "un"
    assert tiktok.caption_track(record)["Url"].endswith("/2.vtt")
    record["video"]["subtitleInfos"] = record["video"]["subtitleInfos"][:1]
    assert tiktok.caption_track(record)["Url"].endswith("/1.vtt")


def test_comments_zero_asks_for_no_comments(rsrc):
    code, out, calls = rsrc(["read", VIDEO_ID, "--comments", "0"], read_page(comments=[]))
    assert code == 0 and calls[0][1]["comment_requests"] == 0
    assert [i["raw"]["kind"] for i in out["items"]] == ["video"]
    assert not any(n.startswith("0 of --comments") for n in out["meta"]["notes"])


def test_comments_are_capped_and_requests_sized_to_the_count(rsrc):
    code, out, calls = rsrc(["read", VIDEO_ID, "--comments", "4"], read_page())
    assert len(out["items"]) == 5 and calls[0][1]["comment_requests"] == 2
    code, out, calls = rsrc(["read", VIDEO_ID, "--comments", "100"], read_page())
    assert calls[0][1]["comment_requests"] == 6


@pytest.mark.parametrize("argv", [["--comments", "101"], ["--comments", "-1"], ["--words", "0"]])
def test_read_option_ranges(rsrc, argv):
    code, out, calls = rsrc(["read", VIDEO_ID, *argv])
    assert code == 2 and out["error"]["code"] == "usage" and calls == []


def test_a_refused_comment_page_keeps_the_video_and_earlier_comments(rsrc):
    comments = [ok(RECORDED["comments"][0]), {"status": 429, "body": None, "blocked": False}]
    code, out, calls = rsrc(["read", VIDEO_ID], read_page(comments=comments))
    assert code == 1 and out["error"]["code"] == "rate_limited"
    assert len(out["items"]) == 4
    assert out["items"][0]["raw"]["transcript"]["status"] == "not_fetched"
    assert [c for c in calls if c[0] == "caption"] == []


@pytest.mark.parametrize("answer", [
    {"status": 404, "body": None, "blocked": False},
    ok({"status_code": 0}),
    ok({"status_code": 0, "has_more": 1}),
], ids=["404", "no list, no end", "no list, more"])
def test_an_unread_comment_answer_fails_and_keeps_the_video(rsrc, answer):
    code, out, _ = rsrc(["read", VIDEO_ID], read_page(comments=[answer]))
    assert code == 1 and out["error"]["code"] == "upstream_error"
    assert [i["raw"]["kind"] for i in out["items"]] == ["video"]


def test_comments_without_a_list_end_the_list_only_when_has_more_is_0(rsrc):
    code, out, _ = rsrc(["read", VIDEO_ID], read_page(comments=[ok({"status_code": 0, "has_more": 0})]))
    assert code == 0 and len(out["items"]) == 1
    assert "0 of --comments 20: TikTok listed no more top-level comments" in out["meta"]["notes"]


@pytest.mark.parametrize("failed, code, said", [
    ({"status": None, "body": None, "blocked": False}, "network_error", "did not answer"),
    ({"status": 502, "body": None, "blocked": False}, "upstream_error", "HTTP 502"),
], ids=["dropped connection", "502"])
def test_an_outage_is_not_a_changed_page(rsrc, failed, code, said):
    _, out, _ = rsrc(["read", VIDEO_ID], read_page(detail=failed))
    assert out["error"]["code"] == code and said in out["error"]["message"]
    assert "may have changed" not in out["error"]["message"]

    # The captions come from another server, so a comment outage does not cost the transcript.
    _, out, _ = rsrc(["read", VIDEO_ID], read_page(comments=[failed]))
    assert out["error"]["code"] == code and "may have changed" not in out["error"]["message"]
    assert out["items"][0]["raw"]["transcript"]["status"] == "ok"


def test_details_kept_back_by_the_page_leave_the_comments(rsrc):
    code, out, calls = rsrc(["read", VIDEO_URL], read_page(detail={"status": 200, "body": None, "blocked": False}))
    assert calls[0][1]["url"] == VIDEO_URL and len(calls) == 1
    assert code == 1 and out["error"]["code"] == out["meta"]["attempts"][0]["outcome"] == "upstream_error"
    assert "kept them back" in out["error"]["message"]
    assert len(out["items"]) == 6 and {(i["raw"]["kind"], i["url"]) for i in out["items"]} == {("comment", VIDEO_URL)}
    assert "no video details, so no video item and no transcript" in out["meta"]["notes"]

    # A refusal of the comments still outranks it.
    refused = [{"status": 429, "body": None, "blocked": False}]
    _, out, _ = rsrc(["read", VIDEO_ID], read_page(detail={"status": 200, "body": None, "blocked": False}, comments=refused))
    assert out["error"]["code"] == "rate_limited"


def test_an_empty_answer_says_what_it_means(rsrc):
    empty = {"status": 200, "body": None, "empty": True, "blocked": False}
    code, out, _ = rsrc(["read", VIDEO_ID], read_page(comments=[empty]))
    assert code == 1 and "requests it does not trust" in out["error"]["message"]
    assert out["items"][0]["raw"]["transcript"]["status"] == "ok"


def test_a_bare_id_opens_the_video_page(rsrc):
    assert rsrc(["read", VIDEO_ID], read_page())[2][0][1]["url"] == f"https://www.tiktok.com/@_/video/{VIDEO_ID}"


@pytest.mark.parametrize("account, code", [(None, "network_error"), (502, "upstream_error")])
def test_an_unanswered_account_check_is_not_a_changed_page(rsrc, account, code):
    _, out, _ = rsrc(["search", "claude"], search_page(signed_in=None, account_status=account))
    assert out["error"]["code"] == code and "the account check" in out["error"]["message"]
    _, out, _ = rsrc(["read", VIDEO_ID], {**SIGNED_IN, "signed_in": None, "account_status": account})
    assert out["error"]["code"] == code and "may have changed" not in out["error"]["message"]


def test_comments_naming_another_video_are_dropped(rsrc):
    first = copy.deepcopy(RECORDED["comments"][0])
    first["comments"][1]["aweme_id"] = "7000000000000000000"
    code, out, _ = rsrc(["read", VIDEO_ID], read_page(comments=[ok(first), ok(RECORDED["comments"][1])]))
    assert code == 0
    assert first["comments"][1]["cid"] not in [i["id"] for i in out["items"]]
    assert len(out["items"]) == 6
    assert "1 comment(s) naming another video dropped" in out["meta"]["notes"]

    for row in first["comments"]:
        row["aweme_id"] = "7000000000000000000"
    code, out, _ = rsrc(["read", VIDEO_ID, "--comments", "3"], read_page(comments=[{**ok(first), "body": {**first, "has_more": 0}}]))
    assert code == 1 and out["error"]["code"] == "upstream_error"


def test_a_stuck_comment_cursor_is_named(rsrc):
    stuck = {**RECORDED["comments"][0], "cursor": 0}
    code, out, _ = rsrc(["read", VIDEO_ID], read_page(comments=[ok(stuck)]))
    assert code == 0 and "3 of --comments 20: TikTok sent no new comment cursor" in out["meta"]["notes"]


def test_a_comment_page_404_and_a_search_404_are_not_a_missing_video(rsrc):
    code, out, _ = rsrc(["search", "claude"], search_page({"status": 404, "body": None, "blocked": False}))
    assert code == 1 and out["error"]["code"] == "upstream_error"


def test_a_different_video_is_a_mismatch(rsrc):
    code, out, _ = rsrc(["read", "7000000000000000000"], read_page())
    assert code == 1 and out["error"]["code"] == "url_mismatch" and out["items"] == []
    assert out["meta"]["rejected"] == [{"url": VIDEO_URL, "reason": "url_mismatch"}]


DETAIL = RECORDED["detail"]
CLASSIFIED = {
    "ok": ({}, ok(DETAIL), None),
    "document 429": ({"status": 429, "signed_in": None, "account_status": None}, None, "rate_limited"),
    "api 429": ({}, {"status": 429, "body": None, "blocked": False}, "rate_limited"),
    "captcha on load": ({"blocked": True, "signed_in": None, "account_status": None}, None, "blocked"),
    "captcha after the request": ({}, {**ok(DETAIL), "blocked": True}, "blocked"),
    "document 403": ({"status": 403, "signed_in": None, "account_status": None}, None, "blocked"),
    "api 403": ({}, {"status": 403, "body": None, "blocked": False}, "blocked"),
    "signed out": ({"signed_in": False}, None, "auth_failed"),
    "api 401": ({}, {"status": 401, "body": None, "blocked": False}, "auth_failed"),
    "gone": ({}, ok({"statusCode": 10204, "status_code": 10204, "status_msg": ""}), "not_found"),
    "gone, as TikTok answered live": ({}, ok({"statusCode": 10204, "status_code": 0, "status_msg": ""}), "not_found"),
    "private": ({}, ok({"statusCode": 10216, "status_code": 10216, "status_msg": ""}), "not_found"),
    "unknown status code": ({}, ok({"statusCode": 10101, "status_code": 10101}), "upstream_error"),
    "no item": ({}, ok({"statusCode": 0, "status_code": 0, "itemInfo": {}}), "upstream_error"),
    "not JSON": ({}, {"status": 200, "body": None, "blocked": False}, "upstream_error"),
    "account check unreadable": ({"signed_in": None, "account_status": 500}, None, "upstream_error"),
    "detail 404": ({}, {"status": 404, "body": None, "blocked": False}, "not_found"),
    "account 404": ({"signed_in": None, "account_status": 404}, None, "upstream_error"),
    "document 404": ({"status": 404}, ok(DETAIL), None),
    "document 404 with no answer to read": ({"status": 404}, None, "upstream_error"),
    "captcha beside an unread account check": ({"signed_in": None, "account_status": 200, "blocked": True}, ok(DETAIL), "blocked"),
    "no status code": ({}, ok({"itemInfo": DETAIL["itemInfo"]}), "upstream_error"),
    "status code not an integer": ({}, ok({**DETAIL, "statusCode": {"code": 1}, "status_code": 0}), "upstream_error"),
    "429 beside a malformed code": ({}, {"status": 429, "body": {"statusCode": [10204]}, "blocked": False},
                                    "rate_limited"),
}


@pytest.mark.parametrize("state, detail, code", CLASSIFIED.values(), ids=CLASSIFIED.keys())
def test_each_page_state_has_one_outcome(rsrc, state, detail, code):
    # Unreadable details no longer end the read, so those cases have no comments to keep here.
    comments = [] if code == "upstream_error" else [ok(c) for c in RECORDED["comments"]]
    page = {**SIGNED_IN, **state, "detail": detail, "comments": comments}
    exit_code, out, _ = rsrc(["read", VIDEO_ID], page)
    if code is None:
        assert exit_code == 0 and out["ok"]
        return
    assert exit_code == 1 and out["error"]["code"] == code and out["items"] == []
    assert out["meta"]["attempts"][0]["outcome"] == code
    if code == "auth_failed":
        assert "sign in to TikTok in Ego Lite" in out["error"]["message"]


def test_signed_out_search_is_auth_failed_and_returns_nothing(rsrc):
    code, out, _ = rsrc(["search", "claude"], search_page(signed_in=False))
    assert code == 1 and out["error"]["code"] == "auth_failed" and out["items"] == []


def test_missing_ego_browser_is_a_config_error(rsrc):
    code, out, _ = rsrc(["search", "claude"], browser_error=proc.Missing("ego-browser"))
    assert code == 2 and out["error"]["code"] == "config" and "Ego Lite" in out["error"]["message"]


def test_a_timeout_closes_the_task_space(rsrc):
    code, out, calls = rsrc(["read", VIDEO_ID], browser_error=proc.Timeout("slow"))
    assert code == 1 and out["error"]["code"] == "timeout"
    assert calls[-1] == ("cleanup", calls[0][1]["space"])


def test_output_without_a_result_line_fails(capsys):
    ctx = cli.Context(environ={}, runner=lambda argv, timeout, **kw: proc.Result(0, "", "Ego Lite is not running"))
    code = cli.main(["tiktok", "search", "claude"], ctx)
    out = json.loads(capsys.readouterr().out)
    assert code == 1 and out["error"]["code"] == "upstream_error"
    assert out["error"]["message"] == "ego-browser printed no result: Ego Lite is not running"


def test_brief_keeps_the_transcript_and_distinguishes_comments(rsrc):
    code, out, _ = rsrc(["read", VIDEO_ID, "--brief"], read_page())
    assert code == 0
    transcript = out["items"][0]["raw"]["transcript"]
    assert transcript["status"] == "ok" and transcript["text"].startswith("[00:00] Claude Code")
    assert out["items"][1]["raw"]["kind"] == "comment"
