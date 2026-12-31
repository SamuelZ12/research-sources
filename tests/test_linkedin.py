import json
import re
from pathlib import Path

import pytest

from rsrc import cli
from rsrc.channels import check

FIX = Path(__file__).parent / "fixtures"
VIDEO = (FIX / "linkedin_video.html").read_bytes()
POST = (FIX / "linkedin_post.html").read_bytes()
ALIAS = "https://ca.linkedin.com/posts/our-recent-segment-on-cnbc-covers-all-things-ugcPost-7442323735535202304-YPvZ/?trk=example"
URL = check.LINKEDIN_POST


def read(capsys, url, answer):
    calls = []

    def send(method, address, headers, body):
        calls.append(address)
        assert method == "GET" and headers == {"User-Agent": "research-sources"} and body is None
        return answer

    ctx = cli.Context(environ={}, transport=send, runner=lambda *_: pytest.fail("opened browser"))
    code = cli.main(["linkedin", "read", url], ctx)
    return code, json.loads(capsys.readouterr().out), calls


def test_video_alias(capsys):
    code, out, calls = read(capsys, ALIAS, (200, VIDEO))
    # The request names the post by ID, so an inexact /posts/ slug cannot cause a 404.
    assert code == 0 and calls == ["https://www.linkedin.com/feed/update/urn:li:ugcPost:7442323735535202304/"]
    post, first, second = out["items"]
    assert post["author"] == "Aaru" and "7442325358646853632" in post["url"]
    assert post["id"] == "7442323735535202304" and post["text"].endswith("Squawk Box team.")
    assert post["raw"]["transcript"] and post["raw"]["duration"] == "PT12M19S"
    assert post["raw"]["contentUrl"] == "https://media.example.test/video.mp4?expires=1700000000&format=mp4"
    assert post["raw"]["embedUrl"] == "https://www.example.test/embed/video"
    assert post["raw"]["thumbnailUrl"] == "https://media.example.test/thumbnail.jpg"
    assert post["raw"]["caption"]["contentUrl"] == "https://media.example.test/captions.vtt?expires=1700000000"
    assert post["published_at"] == "2026-03-24T21:43:57.172Z"
    assert post["engagement"] == {"reactions": 450, "comments": 29}
    assert first["author"] == "Reader 1" and first["engagement"] == {"reactions": 8}
    assert second["published_at"] and second["text"]
    assert "2 of 29" in out["meta"]["notes"][0]


def test_social_post(capsys):
    code, out, calls = read(capsys, URL, (200, POST))
    post = out["items"][0]
    assert code == 0 and calls == [URL] and out["input"] == {"url": URL}
    assert post["text"].endswith("https://pika.art/blog") and post["author"] == "Pika"
    assert post["published_at"] == "2024-06-05T23:03:12.908Z"
    assert post["raw"]["image"] == {"@type": "ImageObject", "url": "https://media.example.test/post.jpg?width=1200"}
    assert out["items"][1]["raw"]["post_id"] == post["id"]


def test_post_with_non_ascii_slug(capsys):
    """LinkedIn keeps letters such as ş and ğ in a post's slug, percent-encoded, in its links and data."""
    slug = "ergin-akta%C5%9F-bba959152_karakter-de%C4%9Fi%C5%9Fmeze%C4%9Frinin-g%C3%B6lgesi-de-e%C4%9Fri"
    address = f"https://tr.linkedin.com/posts/{slug}-activity-7204256477832753153-4eeh"
    page = POST.replace(b"https://www.linkedin.com/posts/pika-labs_pika-blog-activity-7204256477832753153-1shK",
                        address.encode())
    code, out, calls = read(capsys, address, (200, page))
    assert code == 0 and calls == [URL]
    assert out["items"][0]["url"] == f"https://www.linkedin.com/posts/{slug}-activity-7204256477832753153-4eeh/"


@pytest.mark.parametrize("url", ["https://linkedin.com/in/alex", "https://linkedin.com/company/x",
                                 "https://linkedin.com/search/results/all", "https://linkedin.com/feed/",
                                 "https://linkedin.com/jobs/view/20", URL.replace(".com", ".com.evil.test"),
                                 "https://www.linkedin.com/posts/a%5Cb-activity-7204256477832753153-1shK"])
def test_reject_before_request(capsys, url):
    code, out, calls = read(capsys, url, (200, POST))
    assert code == 2 and out["error"]["code"] == "usage" and not calls and out["input"] is None


@pytest.mark.parametrize("answer,expected", [
    ((404, (FIX / "linkedin_missing.html").read_bytes()), "not_found"),
    ((307, {}, b""), "blocked"),
    ((307, {"Location": "https://www.linkedin.com/signup/cold-join?session_redirect=x"}, b""), "not_found"),
    ((302, {"Location": "/authwall"}, b""), "auth_failed"),
    ((200, b"<title>Sign in | LinkedIn</title>"), "auth_failed"),
    ((200, b'<meta name="pageKey" content="checkpoint_challenge">'), "blocked"),
    ((403, b""), "blocked"), ((999, b""), "blocked"), ((429, b""), "rate_limited"),
    ((200, b"<html>"), "blocked"), ((200, b""), "upstream_error"),
    ((200, VIDEO), "url_mismatch"),
    ((200, POST.replace(b"7204256477832753153", b"7204256477832753154", 1)), "url_mismatch"),
    ((200, POST.replace(b"data-featured-activity-urn=", b"data-unrelated=")), "upstream_error"),
    ((200, POST.replace(b'"articleBody"', b'"summary"')), "upstream_error"),
])
def test_unreadable(capsys, answer, expected):
    code, out, calls = read(capsys, URL, answer)
    assert code == 1 and calls == [URL] and not out["items"] and not out["ok"]
    assert out["error"]["code"] == expected
    if expected in ("blocked", "auth_failed", "rate_limited"):
        assert "Wait" in out["error"]["message"]


def test_forum_post_type_among_other_cards(capsys):
    """A person's post can be typed DiscussionForumPosting, on a page that also lists their other posts."""
    page = (FIX / "linkedin_forum_post.html").read_bytes()
    address = "https://www.linkedin.com/posts/author-1_inexact-title-activity-7508928597705904128-zzzz/"
    code, out, calls = read(capsys, address, (200, page))
    assert code == 0 and calls == ["https://www.linkedin.com/feed/update/urn:li:activity:7508928597705904128/"]
    post, comment = out["items"]
    assert post["author"] == "Author 1" and post["raw"]["type"] == "DiscussionForumPosting"
    assert post["published_at"] == "2026-09-24T16:41:26.839Z"
    assert post["engagement"]["comments"] == 45 and comment["text"] == "Rendered comment 1."
    assert "1 of 45" in out["meta"]["notes"][0]


SCRIPT_PAGE = (FIX / "linkedin_post_script_page.html").read_bytes()
SHARE_URL = "https://www.linkedin.com/feed/update/urn:li:share:7204256477245489152/"


def test_script_built_post_page(capsys):
    """Measured Dec 2026: about 1 logged-out answer in 13 is a script-built page with no post card."""
    code, out, calls = read(capsys, URL, (200, SCRIPT_PAGE))
    assert code == 0 and calls == [URL] and out["ok"]
    post, first, second = out["items"]
    assert post["id"] == "7204256477832753153" and post["author"] == "Pika"
    assert post["text"].endswith("https://pika.art/blog") and post["published_at"] == "2024-06-05T23:03:12.908Z"
    assert post["engagement"] == {"reactions": 396, "comments": 23}
    assert first["author"] == "Reader 1" and second["text"] == "Way to go!"
    assert "2 of 23" in out["meta"]["notes"][0]


def test_script_built_page_repeats_its_thread(capsys):
    thread = re.search(rb'"threadUrn".*?"rootUrn":"[^"]*"', SCRIPT_PAGE)[0]
    page = SCRIPT_PAGE.replace(b"</body>", b"<script>'" + thread + b"'</script></body>")
    code, out, _ = read(capsys, URL, (200, page))
    assert code == 0 and out["items"][0]["id"] == "7204256477832753153"


def test_script_built_page_read_by_share_id(capsys):
    code, out, calls = read(capsys, SHARE_URL, (200, SCRIPT_PAGE))
    assert code == 0 and calls == [SHARE_URL] and out["items"][0]["id"] == "7204256477245489152"


@pytest.mark.parametrize("url,page,expected", [
    (SHARE_URL, SCRIPT_PAGE.replace(b'"rootUrn":"urn:li:share:7204256477245489152"',
                                    b'"rootUrn":"urn:li:share:7204256477245489153"'), "url_mismatch"),
    (URL, SCRIPT_PAGE.replace(b'"threadUrn"', b'"otherUrn"'), "upstream_error"),
    (URL, SCRIPT_PAGE.replace(b'"activityId":"7204256477832753153"', b'"activityId":"7204256477832753154"'),
     "upstream_error"),
    (URL, SCRIPT_PAGE.replace(b'content="d_public_post_jsbeacon"', b'content="d_other_page"'), "upstream_error"),
])
def test_script_built_page_unreadable(capsys, url, page, expected):
    code, out, _ = read(capsys, url, (200, page))
    assert code == 1 and not out["items"] and out["error"]["code"] == expected


def test_unparsed_post_page_is_not_a_block(capsys):
    page = b'<meta name="pageKey" content="d_public_post"><p>layout this reader does not know</p>'
    code, out, _ = read(capsys, URL, (200, page))
    assert code == 1 and out["error"]["code"] == "upstream_error" and not out["items"]



PROFILE = (FIX / "linkedin_profile.html").read_bytes()
PROFILE_URL = "https://ca.linkedin.com/in/alex-example-12345/?trk=example"


def read_profile(capsys, url, answer):
    calls = []

    def send(method, address, headers, body):
        calls.append(address)
        assert method == "GET" and headers == {"User-Agent": "facebookexternalhit/1.1"} and body is None
        return answer

    ctx = cli.Context(environ={}, transport=send, runner=lambda *_: pytest.fail("opened browser"))
    code = cli.main(["linkedin", "profile", url], ctx)
    return code, json.loads(capsys.readouterr().out), calls


def test_profile(capsys):
    code, out, calls = read_profile(capsys, PROFILE_URL, (200, PROFILE))
    assert code == 0 and calls == ["https://www.linkedin.com/in/alex-example-12345"]
    assert out["input"] == {"url": PROFILE_URL}
    [person] = out["items"]
    assert person["id"] == "alex-example-12345" and person["author"] == "Alex Example"
    assert person["url"] == "https://www.linkedin.com/in/alex-example-12345"
    assert person["title"] == "Alex Example - Example Labs | LinkedIn"
    assert person["text"] == "Building agents for everyone." and person["engagement"] == {"followers": 2607}
    raw = person["raw"]
    assert raw["location"] == "San Francisco, California, United States" and raw["connections"] == "500+"
    assert raw["works_for"] == [{"name": "Example Labs", "url": "https://www.linkedin.com/company/example-labs",
                                 "location": "Singapore, Singapore"}]
    assert [school["name"] for school in raw["education"]] == ["Example University", None]
    assert raw["education"][0]["start"] == 2018 and raw["education"][1]["end"] == 2018
    assert raw["image"] == "https://media.example.test/profile.jpg"
    assert "no headline" in out["meta"]["notes"][0]


@pytest.mark.parametrize("url", [URL, "https://linkedin.com/company/x", "https://linkedin.com/in/",
                                 "https://linkedin.com/in/alex/details/experience", "http://linkedin.com/in/alex",
                                 "https://linkedin.com.evil.test/in/alex"])
def test_profile_rejects_before_request(capsys, url):
    code, out, calls = read_profile(capsys, url, (200, PROFILE))
    assert code == 2 and out["error"]["code"] == "usage" and not calls


@pytest.mark.parametrize("answer,expected", [
    ((404, (FIX / "linkedin_profile_missing.html").read_bytes()), "not_found"),
    ((999, b""), "blocked"), ((429, b""), "rate_limited"), ((403, b""), "blocked"),
    ((302, {"Location": "https://www.linkedin.com/authwall?trk=x"}, b""), "auth_failed"),
    ((301, {"Location": "https://www.linkedin.com/in/alex-example-12345/"}, b""), "blocked"),
    ((200, b"<title>Sign in | LinkedIn</title>"), "auth_failed"),
    ((200, b"<html>"), "blocked"),
    ((200, re.sub(rb',\{"@context":"http://schema.org","@type":"Person".*?\}\]\}</script>', b"]}</script>", PROFILE,
                  flags=re.S).replace(b"connections on LinkedIn. View", b"relations. Consultez")), "upstream_error"),
    ((200, PROFILE.replace(b"in/alex-example-12345", b"in/someone-else")), "url_mismatch"),
])
def test_profile_unreadable(capsys, answer, expected):
    code, out, calls = read_profile(capsys, PROFILE_URL, answer)
    assert code == 1 and len(calls) == 1 and not out["items"] and out["error"]["code"] == expected


@pytest.mark.parametrize("old,new", [
    (b'"sameAs":"https://www.linkedin.com/in/alex-example-12345","url":"https://www.linkedin.com/in/alex-example-12345"',
     b'"sameAs":"https://www.linkedin.com/in/alex-example-12345","url":"https://www.linkedin.com/in/someone-else"'),
])
def test_profile_record_names_other_person(capsys, old, new):
    code, out, _ = read_profile(capsys, PROFILE_URL, (200, PROFILE.replace(old, new)))
    assert code == 1 and out["error"]["code"] == "url_mismatch"


def test_profile_lone_records_and_counts(capsys):
    page = PROFILE.replace(b'"worksFor":[{', b'"worksFor":{').replace(b'"member":{"@type":"OrganizationRole"}},{"@type":"Organization","location":"Shanghai, China","member":{"@type":"OrganizationRole"}}]', b'"member":{"@type":"OrganizationRole"}}')
    page = page.replace(b"Building agents for everyone. \xc2\xb7 Experience", b"Made 20 connections at a conference. \xc2\xb7 Experience")
    page = page.replace(b'"interactionType":"https://schema.org/FollowAction"', b'"interactionType":"https://schema.org/LikeAction"')
    page = page.replace(b'"member":{"@type":"OrganizationRole","startDate":2014,"endDate":2018}', b'"member":{"@type":"OrganizationRole","endDate":2018}')
    code, out, _ = read_profile(capsys, PROFILE_URL, (200, page))
    raw = out["items"][0]["raw"]
    assert code == 0 and raw["works_for"][0]["name"] == "Example Labs" and raw["connections"] == "500+"
    assert raw["education"][1]["end"] == 2018 and out["items"][0]["engagement"] == {}


@pytest.mark.parametrize("answer,expected", [
    ((502, b""), "upstream_error"),
    ((301, {"Location": "https://www.linkedin.com/in/loginov/"}, b""), "blocked"),
])
def test_profile_errors_not_mistaken(capsys, answer, expected):
    code, out, _ = read_profile(capsys, PROFILE_URL, answer)
    assert code == 1 and out["error"]["code"] == expected


@pytest.mark.parametrize("answer,expected", [
    ((503, b'<meta name="pageKey" content="error">'), "upstream_error"),
    ((200, b""), "upstream_error"),
    ((302, {"Location": "https://[bad/"}, b""), "blocked"),
    ((200, {"Location": "https://[bad/"}, PROFILE), None),
])
def test_profile_odd_answers(capsys, answer, expected):
    code, out, _ = read_profile(capsys, PROFILE_URL, answer)
    assert (out["error"] or {}).get("code") == expected


def test_profile_quotes_slug_and_rejects_lookalike_host(capsys):
    page = PROFILE.replace(b"alex-example-12345", "jos\u00e9".encode())
    code, out, calls = read_profile(capsys, "https://www.linkedin.com/in/jos%C3%A9", (200, page))
    assert code == 0 and calls == ["https://www.linkedin.com/in/jos%C3%A9"]
    assert out["items"][0]["url"] == "https://www.linkedin.com/in/jos%C3%A9"
    code, out, calls = read_profile(capsys, "https://l\u0131nkedin.com/in/alex", (200, PROFILE))
    assert code == 2 and not calls


def test_profile_connections_from_linkedin_suffix(capsys):
    page = PROFILE.replace(b"Building agents for everyone. \xc2\xb7 Experience", b"Hi \xc2\xb7 10 connections on LinkedIn \xc2\xb7 Experience")
    _, out, _ = read_profile(capsys, PROFILE_URL, (200, page))
    assert out["items"][0]["raw"]["connections"] == "500+"


def test_profile_without_person_record(capsys):
    """A profile with public posts has no Person record; the summary line still names the essentials."""
    page = re.sub(rb',\{"@context":"http://schema.org","@type":"Person".*?\}\]\}</script>', b"]}</script>", PROFILE, flags=re.S)
    page = page.replace(b'<link rel="canonical"', b'<meta property="og:image" content="https://media.example.test/og.jpg">\n<link rel="canonical"')
    assert b'"@type":"Person","address"' not in page
    code, out, _ = read_profile(capsys, PROFILE_URL, (200, page))
    [person] = out["items"]
    assert code == 0 and person["author"] == "Alex Example" and person["text"] == "Building agents for everyone."
    assert person["engagement"] == {} and person["raw"]["connections"] == "500+"
    assert person["raw"]["works_for"] == [{"name": "Example Labs", "url": None, "location": None}]
    assert person["raw"]["education"][0]["name"] == "Example University" and person["raw"]["location"] == "San Francisco"
    assert person["raw"]["image"] == "https://media.example.test/og.jpg"
    assert "no structured profile record" in out["meta"]["notes"][1]


def test_profile_follows_country_host_once(capsys):
    answers = iter([(301, {"Location": "https://in.linkedin.com/in/alex-example-12345"}, b""), (200, PROFILE)])
    calls = []

    def send(method, address, headers, body):
        calls.append(address)
        return next(answers)

    ctx = cli.Context(environ={}, transport=send, runner=lambda *_: pytest.fail("opened browser"), sleep=lambda _: None)
    code = cli.main(["linkedin", "profile", PROFILE_URL], ctx)
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and calls == ["https://www.linkedin.com/in/alex-example-12345",
                                   "https://in.linkedin.com/in/alex-example-12345"]
    assert out["meta"]["attempts"][0]["requests"] == 2


def test_profile_person_under_profile_page(capsys):
    """Some pages wrap the Person record in a top-level ProfilePage's mainEntity instead of the @graph list."""
    person = re.search(rb'\{"@context":"http://schema.org","@type":"Person".*?\}(?=\]\}</script>)', PROFILE, re.S)[0]
    page = PROFILE.replace(b"," + person + b"]}", b'],"@type":"ProfilePage","mainEntity":' + person + b"}")
    assert b'"mainEntity"' in page
    code, out, _ = read_profile(capsys, PROFILE_URL, (200, page))
    assert code == 0 and out["items"][0]["engagement"] == {"followers": 2607}
    assert out["items"][0]["raw"]["education"][0]["start"] == 2018


@pytest.mark.parametrize("description,expected", [
    ("Engineer · Open-source maintainer · Experience: Example Labs · 500+ connections on LinkedIn. "
     "View Alex's profile on LinkedIn, a community.",
     {"about": "Engineer · Open-source maintainer", "experience": "Example Labs", "connections": "500+", "name": "Alex"}),
    ("10 connections on LinkedIn. View my work · Location: Leeds · 1 connection on LinkedIn. View Alex’s profile on LinkedIn",
     {"about": "10 connections on LinkedIn. View my work", "location": "Leeds", "connections": "1", "name": "Alex"}),
    ("Experience: - · Location: Paris · 500+ relations. Consultez le profil", {}),
    ("Location: Leeds · 500+ connections on LinkedIn. View the profile", {"connections": "500+", "location": "Leeds"}),
])
def test_profile_summary_line(description, expected):
    from rsrc.channels import linkedin
    assert linkedin.summary_fields(description) == expected


@pytest.mark.parametrize("location,follows", [
    ("//in.linkedin.com/in/alex-example-12345", True),
    ("https://CA.linkedin.com/in/ALEX-example-12345?trk=x", True),
    ("https://linkedin.com/in/alex-example-12345", False),
    ("https://in.linkedin.com/in/someone-else", False),
])
def test_profile_regional_redirect_rules(location, follows):
    from rsrc.channels import linkedin
    found = linkedin.regional_copy(303, {"location": location}, "alex-example-12345")
    assert bool(found) is follows
    if found:
        assert found.endswith(".linkedin.com/in/alex-example-12345") and "?" not in found


def test_brief_includes_video_transcript(capsys):
    _, full, _ = read(capsys, ALIAS, (200, VIDEO))
    transcript = full["items"][0]["raw"]["transcript"]
    ctx = cli.Context(environ={}, transport=lambda *args: (200, VIDEO))
    assert cli.main(["linkedin", "read", ALIAS, "--brief"], ctx) == 0
    post = json.loads(capsys.readouterr().out)["items"][0]
    assert post["raw"]["transcript"]["text"] == transcript[:1000]


def test_brief_keeps_a_profile(capsys):
    _, full, _ = read_profile(capsys, PROFILE_URL, (200, PROFILE))
    whole = full["items"][0]["raw"]
    assert cli.main(["linkedin", "profile", PROFILE_URL, "--brief"], cli.Context(environ={}, transport=lambda *_: (200, PROFILE))) == 0
    raw = json.loads(capsys.readouterr().out)["items"][0]["raw"]
    assert raw["works_for"] and raw["education"] and raw["location"]
    assert raw == {k: v for k, v in whole.items() if k != "image" and v is not None}


@pytest.mark.parametrize("sent, text", [
    ("R&amp;D lead.<br><br>Ask me.", "R&D lead.\n\nAsk me."),
    ("One line.\\nAnother, 5 < 6.", "One line.\nAnother, 5 < 6."),
])
def test_the_about_text_has_no_html(capsys, sent, text):
    body = PROFILE.replace(b'"description":"Building agents for everyone."', f'"description":"{sent}"'.encode())
    assert body != PROFILE
    _, out, _ = read_profile(capsys, PROFILE_URL, (200, body))
    assert out["items"][0]["text"] == text


def test_a_name_ending_in_s_is_read_from_the_summary(capsys):
    body = re.sub(rb',\{"@context":"http://schema.org","@type":"Person".*?\}\]\}</script>', b"]}</script>", PROFILE, flags=re.S)
    body = body.replace("Alex Example\u2019s profile".encode(), "Alex Williams\u2019 profile".encode())
    code, out, _ = read_profile(capsys, PROFILE_URL, (200, body))
    assert code == 0 and out["items"][0]["author"] == "Alex Williams"
