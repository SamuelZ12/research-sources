import json
from pathlib import Path

import pytest

from rsrc import cli, proc

FIX = Path(__file__).parent / "fixtures"
GRID = "xdt_fbsearch__top_serp_graphql"


@pytest.fixture
def recorded():
    return json.loads((FIX / "instagram.json").read_text(encoding="utf-8"))


@pytest.fixture
def search(capsys):
    def run(results, *flags, **state):
        def runner(argv, timeout):
            request = json.loads(argv[3].splitlines()[0].removeprefix("const INPUT = ").removesuffix(";"))
            assert request["url"] == "https://www.instagram.com/explore/search/keyword/?q=desk+%26+chair"
            assert request["pace_ms"] >= 1500
            run.since = request.get("since")
            page = {"status": 200, "signed_in": True, "search": [{"status": 200, "body": r} for r in results], **state}
            return proc.Result(0, "", "RSRC_INSTAGRAM " + json.dumps(page))

        cli.main(["instagram", "search", "desk & chair", *flags], cli.Context(runner=runner))
        return json.loads(capsys.readouterr().out)
    return run


def test_search_results(search, recorded):
    out = search(recorded["search"])
    assert out["ok"] and out["input"]["limit"] == 24
    assert out["meta"]["help"] == ['rsrc instagram read "<url>"']
    assert "help" not in search(recorded["search"], "--fields", "id")["meta"]
    first, reel, _, _, carousel, _ = out["items"]
    assert first["id"] == "Dg8tbyxBb_Y"
    assert first["url"] == "https://www.instagram.com/p/Dg8tbyxBb_Y/"
    assert first["author"] == "homeinnovatorstt"
    assert first["published_at"] == "2026-12-15T00:11:17Z"
    assert first["engagement"] == {"likes": 251, "comments": 10}
    assert first["raw"] == {"kind": "post", "pk": "4052313586755026904"}
    assert first["text"].startswith("Work Smarter. Move More.")
    assert reel["url"] == "https://www.instagram.com/reel/DZxmGrFkWAs/" and reel["raw"]["kind"] == "reel"
    assert carousel["raw"]["kind"] == "carousel"
    assert "6 of --limit 24: stopped after 2 result pages" in out["meta"]["notes"]


def test_two_pages_deduplicated_before_limit(search, recorded):
    pages = recorded["search"]
    for n, page in enumerate(pages):
        items = page["data"][GRID]["edges"][0]["node"]["items"]
        items[:] = [dict(items[0], code=f"post{i}") for i in range(n * 24, (n + 1) * 24)]
    pages[1]["data"][GRID]["edges"][0]["node"]["items"].insert(0, pages[0]["data"][GRID]["edges"][0]["node"]["items"][0])
    for limit in (1, 47, 48):
        out = search(pages, "--limit", str(limit))
        assert [item["id"] for item in out["items"]] == [f"post{i}" for i in range(limit)]


def test_since_and_hidden_counts(search, recorded):
    pages = recorded["search"]
    pages[0]["data"][GRID]["edges"][0]["node"]["items"][0].update(like_and_view_counts_disabled=True, view_count=16)
    out = search(pages, "--since", "2026-12-15")
    assert [item["id"] for item in out["items"]] == ["Dg8tbyxBb_Y", "DhBKL64IeCO"]
    assert out["items"][0]["engagement"] == {"comments": 10}
    assert "4 post(s) published before --since dropped" in out["meta"]["notes"]


def test_since_reaches_the_page_and_a_cut_short_window_is_marked(search, recorded):
    out = search(recorded["search"], "--since", "2026-12-25")
    assert out["items"] == [] and out["meta"]["truncated"] == "request_cap"
    assert search(recorded["search"], "--since", "2024-01-01")["meta"]["truncated"] == "request_cap"  # none was old
    assert search(recorded["search"])["meta"]["truncated"] is None
    search(recorded["search"], "--since", "2026-12-25")
    assert search.since == 1798156800  # 2026-12-25T00:00:00Z
    recorded["search"][-1]["data"][GRID]["page_info"]["has_next_page"] = False
    assert search(recorded["search"], "--since", "2026-12-25")["meta"]["truncated"] is None


def test_challenge_after_the_scroll_keeps_the_first_page(search, recorded):
    out = search(recorded["search"][:1], "--limit", "48", path="/challenge/", blocked=True)
    assert out["error"]["code"] == "blocked" and len(out["items"]) == 3


@pytest.mark.parametrize("state,code", [
    ({"path": "/auth_platform/recaptcha/", "signed_in": False}, "blocked"),
    ({"path": "/challenge/"}, "blocked"), ({"status": 429}, "rate_limited"),
    ({"path": "/accounts/login/"}, "auth_failed"),
])
def test_search_redirects(search, state, code):
    out = search([], **state)
    assert out["error"]["code"] == out["meta"]["attempts"][0]["outcome"] == code and not out["items"]


def test_missing_viewer(search, recorded):
    page = recorded["search"][0]
    del page["data"]["xdt_viewer"]
    out = search([page])
    assert out["error"]["code"] == "auth_failed" and out["items"] == []


def test_changed_grid(search, recorded):
    page = recorded["search"][0]
    page["data"][GRID]["edges"][0]["node"] = {"new_items": []}
    out = search([page])
    assert out["error"]["code"] == "upstream_error" and out["items"] == []
