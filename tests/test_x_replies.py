import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = "2117770299454177696"


def conversation():
    return json.loads((FIXTURES / "x_fx_conversation.json").read_text(encoding="utf-8"))


def extra_page(*ids, cursor=None):
    replies = [{"id": i, "text": f"reply {i}", "author": {"screen_name": "r"}, "replying_to": {"status": ROOT}}
               for i in ids]
    return {"code": 200, "replies": replies, "cursor": {"bottom": cursor} if cursor else {}}


class FakeFx:
    def __init__(self, pages):
        self.pages = list(pages)
        self.urls = []

    def __call__(self, method, url, headers, body):
        self.urls.append(url)
        status, data = self.pages.pop(0)
        return status, json.dumps(data).encode()

    def params(self, n):
        return {k: v[0] for k, v in parse_qs(urlsplit(self.urls[n]).query).items()}


@pytest.fixture
def run(run_x):
    """`rsrc x replies ARGV`: returns (exit code, the reply records, envelope)."""
    def run(argv, fake):
        code, env, _ = run_x(["replies", *argv], fake)
        return code, [i["raw"] for i in env["items"]], env

    return run


def test_replies_are_tied_to_the_root_and_exclude_it(run):
    fake = FakeFx([(200, conversation()), (200, extra_page())])
    code, lines, _ = run([f"https://x.com/bkdgiffug/status/{ROOT}"], fake)
    assert code == 0
    assert len(lines) == 14
    assert all(r["reply_to_id"] == ROOT and r["id"] != ROOT for r in lines)
    assert all(r["source"] == "fxtwitter" for r in lines)


def test_a_later_page_without_the_post_keeps_its_replies(run):
    """FxTwitter sends `"status": null` on a reply page when its lookup of the post fails."""
    later = extra_page("901", "902") | {"status": None, "thread": []}
    fake = FakeFx([(200, conversation()), (200, later)])
    code, lines, env = run([ROOT], fake)
    assert code == 0 and env["error"] is None
    assert [r["id"] for r in lines][-2:] == ["901", "902"] and len(lines) == 16


def test_rejects_another_conversation_even_when_no_replies(run):
    for rows in (conversation()["replies"], []):
        code, lines, env = run(["1886192184808149383"], FakeFx([(200, conversation() | {"replies": rows})]))
        assert code == 1 and env["error"]["code"] == "url_mismatch" and not lines


@pytest.mark.parametrize("limit", [2, 100])
def test_reply_chains_use_the_limit_and_orphans_are_skipped(run, limit):
    page = conversation()
    direct, orphan, orphan_child, child, grandchild = page["replies"][:5]
    orphan["replying_to"]["status"] = "777"
    orphan_child["replying_to"]["status"] = orphan["id"]
    child["replying_to"]["status"] = direct["id"]
    grandchild["replying_to"]["status"] = child["id"]
    page["replies"] = [direct, orphan, orphan_child, child, grandchild]
    fake = FakeFx([(200, page), (200, extra_page())])

    code, lines, _ = run([ROOT, "--limit", str(limit)], fake)

    assert code == 0
    assert [r["id"] for r in lines] == [r["id"] for r in (direct, child, grandchild)][:limit]
    assert len(fake.urls) == (1 if limit == 2 else 2)


def test_later_page_links_only_to_accepted_replies(run):
    first = conversation()
    direct, orphan, orphan_child, child = first["replies"][:4]
    orphan["replying_to"]["status"] = "777"
    orphan_child["replying_to"]["status"] = orphan["id"]
    child["replying_to"]["status"] = direct["id"]
    first["replies"] = [direct, orphan]
    second = {"code": 200, "replies": [direct, orphan_child, child]}

    code, lines, _ = run([ROOT], FakeFx([(200, first), (200, second)]))

    assert code == 0
    assert [r["id"] for r in lines] == [direct["id"], child["id"]]


@pytest.mark.parametrize("null_entry", [False, True])
def test_reply_without_id_is_rejected(run, null_entry):
    first = conversation()
    direct, missing_id, detached = first["replies"][:3]
    first["replies"] = [direct]
    del missing_id["id"]
    detached["replying_to"] = None
    second = {"code": 200, "replies": [None if null_entry else missing_id, detached]}

    code, lines, env = run([ROOT], FakeFx([(200, first), (200, second)]))

    assert code == 1 and [reply["id"] for reply in lines] == [direct["id"]]
    assert env["error"]["code"] == "upstream_error"


def test_wrong_parent_on_a_later_page_keeps_only_verified_replies(run):
    first = extra_page("101", cursor="more")
    second = extra_page("102")
    second["replies"][0]["replying_to"]["status"] = "999"
    code, lines, env = run([ROOT], FakeFx([(200, first), (200, second)]))
    assert code == 1 and env["error"]["code"] == "url_mismatch"
    assert [r["id"] for r in lines] == ["101"]


def test_reply_with_a_photo_lists_it_in_media(run):
    page = extra_page("1")
    page["replies"][0]["media"] = {"all": [{"type": "photo", "url": "https://pbs.twimg.com/media/r.jpg"}]}
    code, [reply], _ = run([ROOT], FakeFx([(200, page)]))
    assert code == 0
    assert reply["media"] == [{"type": "photo", "url": "https://pbs.twimg.com/media/r.jpg", "duration": None}]


def test_ranking_defaults_to_likes_and_accepts_recency(run):
    fake = FakeFx([(200, extra_page("1"))])
    run([ROOT], fake)
    assert fake.params(0)["ranking_mode"] == "likes"
    fake = FakeFx([(200, extra_page("1"))])
    run([ROOT, "--rank", "recency"], fake)
    assert fake.params(0)["ranking_mode"] == "recency"


def test_follows_cursor_to_next_page(run):
    first = conversation()
    fake = FakeFx([(200, first), (200, extra_page("901", "902"))])
    _, lines, _ = run([ROOT], fake)
    assert len(lines) == 16
    assert fake.params(1)["cursor"] == first["cursor"]["bottom"]


def test_limit_stops_output_and_paging(run):
    fake = FakeFx([(200, conversation())])
    _, lines, _ = run([ROOT, "--limit", "5"], fake)
    assert len(lines) == 5 and len(fake.urls) == 1


def test_page_with_no_new_replies_stops_paging(run):
    first = conversation()
    repeat = extra_page(*[r["id"] for r in first["replies"]], cursor="a-new-cursor")
    fake = FakeFx([(200, first), (200, repeat), (200, extra_page("999"))])
    _, lines, _ = run([ROOT], fake)
    assert len(lines) == 14 and len(fake.urls) == 2


def test_rate_limit_stops_immediately_with_stop_message(run):
    fake = FakeFx([(429, {})] * 3)
    code, lines, env = run([ROOT], fake)
    assert code == 1 and lines == [] and len(fake.urls) == 1
    assert env["error"]["code"] == "rate_limited" and "rate limited" in env["error"]["message"]


def short_conversation(shown):
    first = extra_page("101", "102", cursor="next")
    first["status"] = {"id": ROOT, "replies": shown}
    return [(200, first), (200, extra_page(cursor="after-empty"))]


@pytest.mark.parametrize("rank, hint", [("recency", " --rank likes may return more."), ("likes", "")])
def test_notes_replies_cut_short_when_the_post_shows_more(run, rank, hint):
    code, lines, env = run([ROOT, "--rank", rank, "--limit", "60"], FakeFx(short_conversation(983)))
    assert code == 0 and len(lines) == 2
    assert env["meta"]["notes"] == [f"FxTwitter stopped returning replies after 2; the post shows about 983.{hint}"]


@pytest.mark.parametrize("argv, shown", [([], 2), (["--limit", "2"], 983)])
def test_no_note_when_all_replies_or_the_limit_came_back(run, argv, shown):
    code, lines, env = run([ROOT, "--rank", "recency", *argv], FakeFx(short_conversation(shown)))
    assert code == 0 and len(lines) == 2 and env["meta"]["notes"] == []
