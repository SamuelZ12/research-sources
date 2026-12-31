import json

import pytest

from rsrc import cli, proc

URL = "https://www.linkedin.com/in/ana-example"
ON = {"RSRC_LINKEDIN_LOGIN": "1"}
TOP = ("Ana Example\n\nShe/Her\n\n· 2nd\n\nCEO at Example Labs\n\nToronto, Canada\n\n·\n\nContact info\n\nExample Labs\n\n"
       "6,493 followers\n\n·\n\n500+\n\nconnections\n\nFollow\nMessage")
FOOTER = "\n\nMore profiles for you\n\nBo Other\n\n· 3rd\n\nConnect\n\nAbout\n\nAccessibility\n\nCareers"
POSTS = ["Feed post\n\nAna Example\n\n• 2nd\n\n2d •\n\nSecond to last.\n… more",
         "Feed post\n\nAna Example\n\nreposted this\n\n1w •\n\nPeople you may know\n\nFeed post\n\nis a line I wrote."]


def page(name, path, text, **fields):
    return {"name": name, "path": path, "host": "www.linkedin.com", "status": 200, "title": "(3) Ana Example | LinkedIn",
            "text": text, "notice": None, "login": False, "top": "", "buttons": [], "cards": [], "entries": [], "posts": [],
            "wall": False, "ready": True, **fields}


@pytest.fixture
def pages():
    base = "/in/ana-example/"
    return {
        "profile": page("profile", base, TOP, top=TOP, buttons=["Follow Ana Example", "Message"],
                        cards=[TOP, "About\n\nI build things.\n\nI build things.\n\nSince 2016.\n… more"]),
        "experience": page("experience", base + "details/experience/", "Experience\n\nCEO\n\nExample Labs\n\nEngineer" + FOOTER,
                           entries=["CEO\n\nExample Labs · Full-time\n\nJan 2022 - Present", "Engineer\n\nOther Co\n\n2018 - 2021"]),
        "education": page("education", base + "details/education/", "Education\n\nExample University\n\nBSc\n\n2014 – 2018" + FOOTER),
        "posts": page("posts", base + "recent-activity/all/", "Ana Example\n\nAll activity\n\n" + "\n".join(POSTS) + FOOTER, posts=POSTS),
    }


@pytest.fixture
def full(capsys, pages):
    def invoke(sections=None, expected=0, environ=ON, url=URL, stop_after=None, flags=()):
        calls = []

        def runner(cmd, timeout):
            calls.append(json.loads(cmd[3].splitlines()[0].removeprefix("const INPUT = ").removesuffix(";")))
            names = ["profile", *(name for name, _ in calls[-1]["sections"])][:stop_after]
            answer = {"requests": len(names), "pages": [pages[name] for name in names]}
            return proc.Result(0, "", "RSRC_LINKEDIN " + json.dumps(answer))

        argv = ["linkedin", "full", url, *(["--sections", sections] if sections else []), *flags]
        code = cli.main(argv, cli.Context(environ=environ, runner=runner))
        out = json.loads(capsys.readouterr().out)
        assert code == expected, out["error"]
        return out, calls
    return invoke


@pytest.mark.parametrize("environ", [{}, {"RSRC_LINKEDIN_LOGIN": ""}, {"RSRC_LINKEDIN_LOGIN": "0"}])
def test_off_by_default_opens_no_browser_and_names_the_risk(full, environ):
    out, calls = full(environ=environ, expected=2)
    assert not calls and out["error"]["code"] == "config"
    assert "RSRC_LINKEDIN_LOGIN=1" in out["error"]["message"] and "restrict the account" in out["error"]["message"]


def test_profile_and_work_history(full):
    out, calls = full()
    assert calls[0]["slug"] == "ana-example" and calls[0]["pace_ms"] >= 2000
    assert calls[0]["sections"] == [["experience", "details/experience/"]]
    [person] = out["items"]
    assert (person["author"], person["title"], person["text"]) == ("Ana Example", "CEO at Example Labs", "I build things.\nSince 2016.")
    assert person["url"] == URL and person["engagement"] == {"followers": 6493}
    assert person["raw"] == {
        "kind": "profile", "connection": "2nd", "invite_pending": False, "location": "Toronto, Canada", "connections": "500+",
        "experience": ["CEO\nExample Labs · Full-time\nJan 2022 - Present", "Engineer\nOther Co\n2018 - 2021"]}


def test_brief_keeps_the_work_history(full):
    out, _ = full("experience,education", flags=["--brief"])
    whole, _ = full("experience,education")
    raw = out["items"][0]["raw"]
    assert raw["experience"] and raw["education"] and raw["connection"] == "2nd"
    assert raw == whole["items"][0]["raw"]


def test_education_and_posts_leave_out_other_members(full):
    out, _ = full("education,posts")
    person, first, second = out["items"]
    assert person["raw"]["education"] == ["Example University\nBSc\n2014 – 2018"] and "experience" not in person["raw"]
    assert first["text"] == "Ana Example\n• 2nd\n2d •\nSecond to last."
    assert second["text"].endswith("1w •\nPeople you may know\nFeed post\nis a line I wrote.") and second["raw"] == {"kind": "post", "profile": "ana-example"}
    assert first["url"] is None and first["published_at"] is None


def test_own_profile_has_no_connection_level(full, pages):
    pages["profile"]["top"] = TOP.replace("· 2nd\n\n", "")
    person = full()[0]["items"][0]
    assert person["raw"]["connection"] is None and person["title"] == "CEO at Example Labs"


def test_a_pending_invite_and_an_old_handle_are_reported(full, pages):
    pages["profile"].update(path="/in/ana-new/", buttons=["Pending, click to withdraw invitation sent to Ana Example"])
    out, _ = full()
    assert out["items"][0]["raw"]["invite_pending"] and out["items"][0]["id"] == "ana-new"
    assert "LinkedIn redirected ana-example to ana-new." in out["meta"]["notes"]


def test_an_empty_section_is_empty_and_no_posts_is_no_posts(full, pages):
    pages["education"]["text"] = "Education\n\nNothing to see for now\n\nEducation that Ana adds will appear here." + FOOTER
    pages["posts"]["posts"] = []
    pages["posts"]["text"] = "Ana Example\n\nAll activity\n\nNothing to see for now" + FOOTER
    out, _ = full("education,posts")
    assert out["items"][0]["raw"]["education"] == [] and len(out["items"]) == 1


@pytest.mark.parametrize(("fields", "code"), [
    ({"wall": True, "path": "/checkpoint/challenge/"}, "blocked"),
    ({"wall": True, "notice": "commercial use limit", "login": True}, "rate_limited"),
    ({"wall": True, "status": 999}, "blocked"),
    ({"wall": True, "path": "/authwall"}, "auth_failed"),
    ({"wall": True, "login": True}, "auth_failed"),
    ({"wall": True, "status": 429}, "rate_limited"),
    ({"wall": True, "status": 429, "login": True, "path": "/login"}, "rate_limited"),
    ({"path": "/404/", "ready": False}, "not_found"),
    ({"status": 404, "ready": False}, "not_found"),
    ({"path": "/feed/", "ready": False}, "upstream_error"),
    ({"top": "Something else"}, "upstream_error"),
])
def test_a_bad_profile_page_is_an_error_without_items(full, pages, fields, code):
    pages["profile"].update(fields)
    out, _ = full(expected=1, stop_after=1)
    assert out["error"]["code"] == code and out["items"] == []
    assert out["meta"]["attempts"][0]["outcome"] == code


@pytest.mark.parametrize(("fields", "code"), [
    ({"wall": True, "path": "/checkpoint/challenge/"}, "blocked"),
    ({"ready": False}, "upstream_error"),
    ({"path": "/404/", "ready": False}, "upstream_error"),
    ({"text": "… more"}, "upstream_error"),
    ({"text": "Education" + FOOTER}, "upstream_error"),
    ({"text": "Ausbildung\n\nExample University"}, "upstream_error"),
])
def test_a_bad_section_keeps_the_profile_and_fails(full, pages, fields, code):
    pages["education"].update(fields)
    out, _ = full("education", expected=1)
    assert out["error"]["code"] == code and len(out["items"]) == 1 and "education" not in out["items"][0]["raw"]


def test_a_later_stop_outranks_an_unreadable_page(full, pages):
    pages["profile"]["top"] = "Something else"
    pages["experience"].update(wall=True, ready=False, status=429)
    assert full(expected=1)[0]["error"]["code"] == "rate_limited"


def test_an_activity_page_without_posts_or_an_empty_notice_fails(full, pages):
    pages["posts"].update(posts=["Feed post"], text="Ana Example\n\nAll activity\n\nFeed post")
    assert full("posts", expected=1)[0]["error"]["code"] == "upstream_error"


def test_a_read_that_ends_early_fails(full):
    assert full("experience,posts", expected=1, stop_after=2)[0]["error"]["code"] == "upstream_error"


@pytest.mark.parametrize("url", ["https://www.linkedin.com/in/..%2Ffeed", "https://www.linkedin.com/company/x",
                                 "https://evil.example/in/ana-example", "ana-example"])
def test_only_profile_addresses(full, url):
    out, calls = full(url=url, expected=2)
    assert not calls and out["error"]["code"] == "usage"


def test_unknown_section_is_usage(full):
    assert not full("skills", expected=2)[1]
