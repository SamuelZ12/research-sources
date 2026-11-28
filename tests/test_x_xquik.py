"""`rsrc x`: Xquik API backend for search and timeline, offline via fake transports."""

import http.client
import json
import urllib.request
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from rsrc import cli
from rsrc.channels import x
from rsrc.channels.x import xquik
from rsrc.envelope import ITEM_KEYS
from rsrc.http import TIMEOUT_S, urllib_transport

FIXTURES = Path(__file__).parent / "fixtures"
API_KEY = "XQUIKSENTINEL"
ENGAGEMENT = ("likes", "reposts", "replies", "quotes", "views")


def load(name):
    return json.loads((FIXTURES / name).read_text())


class FakeWeb:
    """Serves (status, body) responses in order, routed by host; records URLs and headers."""

    def __init__(self, xquik_pages=(), fx=(), x_pages=()):
        self.queues = {
            "xquik.com": list(xquik_pages),
            "api.fxtwitter.com": list(fx),
            "x.com": list(x_pages),
        }
        self.urls = []
        self.headers = []

    def __call__(self, method, url, headers, body):
        self.urls.append(url)
        self.headers.append({k.lower(): v for k, v in (headers or {}).items()})
        host = urlsplit(url).hostname
        response = self.queues[host].pop(0)
        if isinstance(response, Exception):
            raise response
        status, data = response
        return status, json.dumps(data).encode() if isinstance(data, dict) else data


@pytest.fixture
def environ(tmp_path):
    return {
        "XQUIK_API_KEY": API_KEY,
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "RSRC_X_ENV": str(tmp_path / "missing-env"),
    }


@pytest.fixture
def run(monkeypatch, capsys, environ):
    monkeypatch.setattr(cli, "CHANNELS", [x])

    def run(argv, transport, env=None):
        ctx = cli.Context(environ=environ if env is None else env, transport=transport, sleep=lambda s: None)
        code = cli.main(["x", *argv], ctx)
        out, err = capsys.readouterr()
        lines = out.splitlines()
        assert len(lines) == 1, out
        return code, json.loads(lines[0]), out + err

    return run


def xq_params(url):
    assert url.startswith("https://xquik.com/api/v1/x/tweets/search?"), url
    return parse_qs(urlsplit(url).query)


def attempts(env):
    return [(a["backend"], a["outcome"], a["requests"]) for a in env["meta"]["attempts"]]


# --- search --------------------------------------------------------------------

def test_search_uses_xquik_by_default_when_api_key_is_configured(run):
    page1 = load("x_xquik_search_latest.json")
    empty = {"tweets": [], "has_next_page": False, "next_cursor": None}
    fake = FakeWeb(xquik_pages=[(200, page1), (200, empty)])

    code, env, output = run(["search", '"Letta Code"'], fake)

    assert code == 0 and env["ok"] is True and env["error"] is None
    assert (env["channel"], env["action"], env["backend"]) == ("x", "search", "xquik")
    assert env["input"]["backend"] == "xquik"
    assert API_KEY not in output
    assert len(env["items"]) == 2
    assert xq_params(fake.urls[0]) == {"q": ['"Letta Code"'], "queryType": ["Latest"], "limit": ["20"]}
    assert xq_params(fake.urls[1])["cursor"] == ["xq_cursor_page_2"]
    assert fake.headers[0]["x-api-key"] == API_KEY
    assert fake.headers[0]["x-xquik-page-budget-ms"] == str(TIMEOUT_S * 1000)

    first, second = env["items"]
    assert tuple(first) == ITEM_KEYS and first["source"] == "xquik"
    assert first["id"] == "2115884941993283956" and first["author"] == "alice"
    assert first["url"] == "https://x.com/alice/status/2115884941993283956"
    assert first["published_at"] == "2026-11-04T12:30:00Z"
    assert first["text"] == "Testing Letta Code on a real repo & comparing notes https://example.com/letta-notes"
    assert first["engagement"] == {"likes": 42, "reposts": 7, "replies": 5, "quotes": 2, "views": 1850}
    assert first["raw"]["media"] == [{
        "type": "video",
        "url": "https://video.twimg.com/amplify_video/2115884803920973824/vid/avc1/1920x1080/high.mp4",
        "duration": 63.6,
    }]
    assert first["raw"]["quoted"] == {
        "id": "2115800000000000001",
        "author": "bob",
        "text": "Original release announcement",
        "media": [{"type": "photo", "url": "https://pbs.twimg.com/media/quoted_photo.png", "duration": None}],
        "text_truncated": False,
        "poll": {
            "choices": [{"label": "Yes", "count": 120}, {"label": "No", "count": 80}],
            "time_left_en": "Final results",
        },
    }
    assert second["id"] == "2115200000000000002" and second["published_at"] == "2026-11-02T15:00:00Z"
    assert second["raw"]["reply_to_id"] == "2115100000000000000"
    assert second["raw"]["text"] == "Full long-form note tweet with <code> and https://example.org/full-post"
    assert "Option A: 31 votes" in second["text"] and "Final results" in second["text"]
    assert second["raw"]["media"] == [{
        "type": "gif",
        "url": "https://video.twimg.com/tweet_video/gif222.mp4",
        "duration": None,
    }]
    assert attempts(env) == [("xquik", "ok", 2)]


def test_search_top_and_windows_pass_expected_parameters(run):
    empty = {"tweets": [], "has_next_page": False}
    fake = FakeWeb(xquik_pages=[(200, empty)])
    code, env, _ = run(["search", "q", "--backend", "xquik", "--top", "--since", "2026-11-01",
                        "--until", "2026-11-05", "--window-days", "7", "--per-window", "250"], fake)
    assert code == 66 and env["ok"] is True and env["items"] == []
    assert xq_params(fake.urls[0]) == {
        "q": ["q since_time:1793491200 until_time:1793836800"],
        "queryType": ["Top"],
        "limit": ["100"],
    }
    assert attempts(env) == [("xquik", "no_results", 1)]


def test_search_stops_when_has_next_page_is_false_even_with_cursor(run):
    page = load("x_xquik_search_latest.json") | {"has_next_page": False, "next_cursor": "ignored"}
    fake = FakeWeb(xquik_pages=[(200, page)])
    code, env, _ = run(["search", "q", "--backend", "xquik"], fake)
    assert code == 0 and len(env["items"]) == 2 and len(fake.urls) == 1


def test_search_request_cap_truncates_and_keeps_earlier_items(run):
    page = load("x_xquik_search_latest.json")
    fake = FakeWeb(xquik_pages=[(200, page), (200, page)])
    code, env, _ = run(["search", "q", "--backend", "xquik", "--max-requests", "1", "--limit", "10"], fake)
    assert code == 0 and env["ok"] is True and len(env["items"]) == 2
    assert env["meta"]["truncated"] == "request_cap"
    assert env["warning"] == "Partial X search: returned 2 posts (limit 10); request cap reached."
    assert attempts(env) == [("xquik", "ok", 1)]


def test_search_missing_api_key_is_config_with_zero_requests(run, tmp_path):
    fake = FakeWeb()
    code, env, _ = run(["search", "q", "--backend", "xquik"], fake,
                       env={"RSRC_X_ENV": str(tmp_path / "absent")})
    assert code == 2 and env["error"]["code"] == "config"
    assert "XQUIK_API_KEY" in env["error"]["message"]
    assert fake.urls == [] and env["meta"]["attempts"] == []


@pytest.mark.parametrize(("status", "body", "expected_code", "expected_text"), [
    (401, {"error": "unauthorized"}, "auth_failed", "XQUIK_API_KEY"),
    (402, {"error": "insufficient_credits"}, "blocked", "credits required"),
    (403, {"error": "api_key_paused"}, "blocked", "API key is paused"),
    (403, {"error": "api_key_budget_reached"}, "blocked", "spending cap"),
    (403, {"error": "insufficient_scope"}, "blocked", "read scope"),
    (403, {"error": "ip_not_allowed"}, "blocked", "client IP"),
    (403, {"error": "unknown_reason"}, "blocked", "access refused"),
    (404, {"error": "not_found"}, "upstream_error", "HTTP 404"),
    (429, {"error": "rate_limited"}, "rate_limited", "rate limited"),
    (500, {"error": "internal"}, "upstream_error", "HTTP 500"),
    (503, {"error": "x_api_unavailable"}, "upstream_error", "HTTP 503"),
    (302, b"", "blocked", "unexpected redirect"),
    (200, b"<html>blocked</html>", "blocked", "returned a page"),
    (200, b"not json", "upstream_error", "non-JSON"),
    (200, b"[]", "upstream_error", "unrecognized response"),
    (200, {"status": "ok"}, "upstream_error", "no tweets list"),
    (200, {"tweets": [{"id": "not-a-number"}]}, "upstream_error", "valid ID"),
])
def test_search_error_mapping(run, status, body, expected_code, expected_text):
    fake = FakeWeb(xquik_pages=[(status, body)])
    code, env, _ = run(["search", "q", "--backend", "xquik"], fake)
    assert code == 1 and env["ok"] is False and env["error"]["code"] == expected_code
    assert expected_text in env["error"]["message"]
    assert len(fake.urls) == 1


def test_search_rate_limit_mid_paging_stops_and_keeps_earlier_items(run):
    page = load("x_xquik_search_latest.json")
    fake = FakeWeb(xquik_pages=[(200, page), (429, {"error": "rate_limited"}), (200, page)])
    code, env, _ = run(["search", "q", "--backend", "xquik"], fake)
    assert code == 1 and env["error"]["code"] == "rate_limited"
    assert len(env["items"]) == 2 and len(fake.urls) == 2


def test_errors_never_echo_api_key_or_raw_response_body(run):
    leak = f"leak {API_KEY}".encode()
    for response in [(401, leak), (403, {"error": API_KEY, "message": API_KEY}), (500, leak), (200, b"<html>" + leak)]:
        fake = FakeWeb(xquik_pages=[response])
        code, env, output = run(["search", "q", "--backend", "xquik"], fake)
        assert code == 1 and API_KEY not in output and API_KEY not in json.dumps(env)


# --- fallback order ------------------------------------------------------------

def test_fallback_from_fxtwitter_to_xquik_on_upstream_error(run, environ):
    page = load("x_xquik_search_latest.json") | {"has_next_page": False}
    fake = FakeWeb(fx=[(404, b"")] * 3, xquik_pages=[(200, page)])
    code, env, _ = run(["search", "q"], fake, env=environ | {"RSRC_X_SEARCH": "fxtwitter,xquik"})
    assert code == 0 and env["backend"] == "xquik" and env["input"]["backend"] == "fxtwitter"
    assert attempts(env) == [("fxtwitter", "upstream_error", 3), ("xquik", "ok", 1)]
    assert env["meta"]["notes"] == ["fxtwitter was tried first and failed: fxtwitter search: HTTP 404"]
    assert all(i["source"] == "xquik" for i in env["items"])


def test_fallback_from_xquik_to_fxtwitter_on_upstream_error(run, environ):
    fx_page = load("x_fx_search_latest.json")
    fake = FakeWeb(xquik_pages=[(503, b"")], fx=[(200, fx_page)])
    code, env, _ = run(["search", "q", "--max-requests", "2"], fake,
                       env=environ | {"RSRC_X_SEARCH": "xquik,fxtwitter"})
    assert code == 0 and env["backend"] == "fxtwitter" and env["input"]["backend"] == "xquik"
    assert attempts(env) == [("xquik", "upstream_error", 1), ("fxtwitter", "ok", 1)]
    assert env["meta"]["truncated"] == "request_cap"
    assert env["meta"]["notes"] == ["xquik was tried first and failed: xquik search: HTTP 503"]


@pytest.mark.parametrize(("response", "expected_code"), [
    ((429, {"error": "rate_limited"}), "rate_limited"),
    ((401, {"error": "unauthorized"}), "auth_failed"),
    ((402, {"error": "insufficient_credits"}), "blocked"),
    ((403, {"error": "api_key_paused"}), "blocked"),
    ((200, {"tweets": [], "has_next_page": False}), None),
])
def test_xquik_stop_outcomes_do_not_fall_back_to_fxtwitter(run, environ, response, expected_code):
    fake = FakeWeb(xquik_pages=[response], fx=[(200, load("x_fx_search_latest.json"))])
    code, env, _ = run(["search", "q"], fake, env=environ | {"RSRC_X_SEARCH": "xquik,fxtwitter"})
    assert [urlsplit(u).hostname for u in fake.urls] == ["xquik.com"]
    if expected_code is None:
        assert code == 66 and env["ok"] is True
    else:
        assert code == 1 and env["error"]["code"] == expected_code


# --- timeline ------------------------------------------------------------------

def test_timeline_returns_account_own_posts_and_reposts(run):
    page = load("x_xquik_timeline.json") | {"has_next_page": False}
    fake = FakeWeb(xquik_pages=[(200, page)])
    code, env, output = run(["timeline", "@mitchellh"], fake)

    assert code == 0 and env["ok"] is True and env["action"] == "timeline" and env["backend"] == "xquik"
    assert API_KEY not in output
    assert urlsplit(fake.urls[0]).path == "/api/v1/x/users/mitchellh/tweets"
    assert parse_qs(urlsplit(fake.urls[0]).query) == {"pageSize": ["20"]}
    account, own, repost = env["items"]
    assert account["id"] == "14209226" and account["author"] == "mitchellh" and account["source"] == "xquik"
    assert account["title"] == "Mitchell Hashimoto"
    assert account["published_at"] == "2008-01-29T07:56:05Z"
    assert account["engagement"] == {"followers": 243208, "following": 160, "posts": 41297}
    assert account["raw"]["location"] == "Los Angeles, CA"
    assert account["raw"]["website"] == {"url": "https://mitchellh.com"}
    assert own["id"] == "2123516770812387809" and own["author"] == "mitchellh" and own["source"] == "xquik"
    assert own["text"] == "Shipping the new terminal release today https://ghostty.org/docs"
    assert "reposted_by" not in own["raw"]
    assert repost["id"] == "2123400000000000099" and repost["author"] == "bcherny"
    assert repost["raw"]["reposted_by"] == "mitchellh"


def test_timeline_follows_cursor_and_respects_request_cap(run):
    first = load("x_xquik_timeline.json")
    second = {
        "tweets": [{
            "id": "2123300000000000003",
            "text": "Third post",
            "createdAt": "2026-11-18T12:00:00Z",
            "author": {"id": "14209226", "username": "mitchellh", "name": "Mitchell Hashimoto"},
        }],
        "has_next_page": True,
        "next_cursor": "xq_timeline_cursor_3",
    }
    fake = FakeWeb(xquik_pages=[(200, first), (200, second)])
    code, env, _ = run(["timeline", "mitchellh", "--limit", "10", "--max-requests", "2"], fake)
    assert code == 0 and env["ok"] is True
    assert [i["id"] for i in env["items"][1:]] == ["2123516770812387809", "2123400000000000099", "2123300000000000003"]
    assert parse_qs(urlsplit(fake.urls[1]).query) == {"pageSize": ["8"], "cursor": ["xq_timeline_cursor_2"]}
    assert env["meta"]["truncated"] == "request_cap"
    assert env["warning"] == "Partial X timeline: returned 3 posts (limit 10); request cap reached."


def test_timeline_rejects_another_accounts_posts(run):
    page = load("x_xquik_timeline.json") | {"has_next_page": False}
    fake = FakeWeb(xquik_pages=[(200, page)])
    code, env, _ = run(["timeline", "karpathy"], fake)
    assert code == 1 and env["error"]["code"] == "url_mismatch" and env["items"] == []


@pytest.mark.parametrize(("status", "body", "expected_code", "detail"), [
    (404, {"error": "user_not_found"}, "not_found", "account not found"),
    (403, {"error": "protected_account"}, "blocked", "protected account"),
    (429, {"error": "rate_limited"}, "rate_limited", "rate limited"),
])
def test_timeline_error_statuses(run, status, body, expected_code, detail):
    fake = FakeWeb(xquik_pages=[(status, body)])
    code, env, _ = run(["timeline", "mitchellh", "--backend", "xquik"], fake)
    assert code == 1 and env["error"]["code"] == expected_code and detail in env["error"]["message"]


def test_timeline_empty_is_no_results(run):
    fake = FakeWeb(xquik_pages=[(200, {"tweets": [], "has_next_page": False})])
    code, env, _ = run(["timeline", "mitchellh"], fake)
    assert code == 66 and env["ok"] is True and env["items"] == []
    assert attempts(env) == [("xquik", "no_results", 1)]


def test_timeline_reuses_one_https_connection(run, monkeypatch):
    page = load("x_xquik_timeline.json") | {"has_next_page": False}
    response = BytesIO(json.dumps(page).encode())
    response.status = 200
    response.headers = {}
    connect = Mock()
    connect.return_value.getresponse.return_value = response
    monkeypatch.setattr(http.client, "HTTPSConnection", connect)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})

    code, env, _ = run(["timeline", "mitchellh", "--backend", "xquik"], urllib_transport)
    assert code == 0 and len(env["items"]) == 3
    connect.assert_called_once_with("xquik.com", timeout=TIMEOUT_S)
    connect.return_value.close.assert_called_once_with()


def test_media_and_poll_edge_cases():
    record = xquik.tweet_record({
        "id": "42",
        "text": "Edge cases",
        "author": {"username": "alice"},
        "media": [
            None,
            {"type": "mosaic", "mediaUrl": "https://pbs.twimg.com/m.jpg"},
            {"type": "photo", "mediaUrl": "ftp://bad.example/a.jpg"},
            {"type": "photo", "mediaUrl": "https://pbs.twimg.com/media/ok.jpg"},
            {"type": "video", "durationMillis": float("inf"), "videoVariants": [
                {"contentType": "video/mp4", "url": "https://video.twimg.com/a.mp4", "bitrate": 1000},
            ]},
        ],
        "card": {
            "name": "poll2choice_text_only",
            "bindingValues": {
                "choice1_label": {"string_value": "Yes"},
                "choice1_count": {"string_value": "5"},
                "choice2_label": {"string_value": "No"},
                "choice2_count": {"string_value": "2"},
                "counts_are_final": {"boolean_value": True},
            },
        },
    })
    assert record["media"] == [
        {"type": "photo", "url": "https://pbs.twimg.com/media/ok.jpg", "duration": None},
        {"type": "video", "url": "https://video.twimg.com/a.mp4", "duration": None},
    ]
    assert record["poll"] == {
        "choices": [{"label": "Yes", "count": 5}, {"label": "No", "count": 2}],
        "time_left_en": "Final results",
    }
