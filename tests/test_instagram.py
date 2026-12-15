import json
from pathlib import Path

import pytest

from rsrc import cli, proc
from rsrc.channels import check
from rsrc.channels import instagram as ig

FIX = Path(__file__).parent / "fixtures"
PHOTO = (FIX / "instagram_post.html").read_bytes()
MISSING = (FIX / "instagram_missing.html").read_bytes()
NO_HANDLE = (FIX / "instagram_post_no_handle.html").read_bytes()
NO_HANDLE_ID = "DfSXWd8ARv4"
PHOTO_URL = check.INSTAGRAM_POST
IDENTITY = PHOTO_URL.split("/")[-2]


@pytest.fixture
def cli_read(capsys):
    states = json.loads((FIX / "instagram_fastdl.json").read_text(encoding="utf-8"))

    def read(*, argv=None, answer=(200, PHOTO), state="photo", browser_error=None, download_error=None,
             cleanup_error=False):
        calls = []

        def transport(method, url, headers, body):
            assert (method, headers, body) == ("GET", {"User-Agent": "facebookexternalhit/1.1"}, None)
            calls.append(("metadata", url))
            return answer

        def runner(argv, timeout, **limits):
            if argv[0] == "curl":
                path = Path(argv[argv.index("--output") + 1])
                assert limits == {"file_limit": ig.MAX_BYTES} and "--globoff" in argv
                assert timeout == ig.DOWNLOAD_TIMEOUT
                calls.append(("download", path.name))
                if download_error and path.stem.endswith("-2"):
                    path.write_bytes(b"partial")
                    return proc.Result(22, download_error, "backend details")
                path.write_bytes(b"media file")
                mime = "Video/MP4" if path.suffix == ".mp4" else "Image/JPEG; x-test=1"
                return proc.Result(0, f"200 {mime}", "")
            assert argv[:3] == ["ego-browser", "nodejs", "-e"]
            inputs = json.loads(argv[3].splitlines()[0].removeprefix("const INPUT = ").removesuffix(";"))
            if "listTaskSpaces()" in argv[3]:
                calls.append(("cleanup", inputs["space"]))
                return proc.Result(int(cleanup_error), "", "")
            calls.append(("fastdl", inputs))
            if browser_error:
                raise browser_error
            return proc.Result(0, "", "unrelated output\nRSRC_INSTAGRAM " + json.dumps(states[state]) + "\n")

        ctx = cli.Context(transport=transport, runner=runner)
        code = cli.main(argv or ["instagram", "read", PHOTO_URL], ctx)
        return code, json.loads(capsys.readouterr().out), calls

    return read


@pytest.mark.parametrize(("supplied_path", "requested_kind"), [
    ("/video/{id}/", "reel"), ("/reels/{id}", "reel"), ("/reel/{id}/", "reel"),
    ("/tv/{id}/", "tv"), ("/p/{id}/", "p"), ("/nasa/p/{id}/", "p"), ("/nasa/reel/{id}/", "reel"),
])
def test_post_permalink_and_caption(cli_read, supplied_path, requested_kind):
    supplied = "https://instagram.com" + supplied_path.format(id=IDENTITY) + "?tracking=value#fragment"
    code, out, calls = cli_read(argv=["instagram", "read", supplied])
    assert code == 0 and out["ok"]
    assert calls[0] == ("metadata", f"https://www.instagram.com/{requested_kind}/{IDENTITY}/")
    assert calls[1][0] == "fastdl" and calls[1][1]["url"] == f"https://www.instagram.com/nasa/p/{IDENTITY}/"
    assert len(calls) == 2 and "tracking" not in json.dumps(out)
    post, = out["items"]
    assert post["id"] == IDENTITY and post["url"] == calls[1][1]["url"]
    assert post["author"] == "nasa"
    assert post["title"] == post["text"]
    assert post["title"].startswith("The sounds of Earth have traveled nearly a light-day away.")
    media = post["raw"]["media"]
    assert [item["type"] for item in media] == ["image"]
    assert all("path" not in item for item in media)
    assert post["raw"]["thumbnail"] == "https://media.example.test/thumbnail.jpg"
    assert any("expire" in note for note in out["meta"]["notes"])


@pytest.mark.parametrize("url", ["https://instagram.com/nasa/", "https://instagram.com/reel/",
                                 "https://instagram.com.evil.test/p/ABC/",
                                 "https://www.instagram.com@evil.test/p/ABC/",
                                 "https://instagram.com/p/x%2Fy/", "https://instagram.com/nasa/tv/ABC/"])
def test_usage_stops_before_request(cli_read, url):
    code, out, calls = cli_read(argv=["instagram", "read", url])
    assert code == 2 and out["error"]["code"] == "usage" and calls == []


@pytest.mark.parametrize(("answer", "expected"), [
    ((302, {"Location": "/accounts/login/?next=%2Fp%2Fabc%2F&is_from_rle"}, b""), "rate_limited"),
    ((302, {"Location": "/accounts/login/"}, b""), "auth_failed"),
    ((429, b""), "rate_limited"), ((403, b""), "blocked"), ((404, b""), "not_found"),
    ((200, MISSING), "not_found"),
    ((200, PHOTO.replace(IDENTITY.encode(), b"Different")), "url_mismatch"),
    ((200, b"<html><title>Just a moment...</title></html>"), "blocked"),
    ((200, b"<html>"), "upstream_error"),
])
def test_metadata_refusal_stops_before_fastdl(cli_read, answer, expected):
    code, out, calls = cli_read(answer=answer)
    assert code == 1 and out["error"]["code"] == expected and out["items"] == []
    assert calls == [("metadata", PHOTO_URL)]


@pytest.mark.parametrize(("state", "expected"), [
    ("private", "not_found"), ("missing", "not_found"), ("empty", "upstream_error"),
    ("rate", "rate_limited"), ("challenge", "blocked"), ("bad_link", "upstream_error"),
    ("timeout", "timeout"), ("ambiguous_link", "upstream_error"),
])
def test_failed_media_lookup(cli_read, state, expected):
    code, out, calls = cli_read(state=state)
    assert code == 1 and out["error"]["code"] == expected and out["items"] == []
    assert len(calls) == 2 and calls[-1][0] == "fastdl"


def test_timed_out_browser_space_is_cleaned_up(cli_read):
    code, out, calls = cli_read(browser_error=proc.Timeout("unsafe upstream detail"))
    assert code == 1 and out["error"]["code"] == "timeout" and out["items"] == []
    assert "unsafe upstream detail" not in json.dumps(out)
    assert calls[2] == ("cleanup", calls[1][1]["space"])


def test_download(cli_read, tmp_path):
    directory = tmp_path / "downloads"
    code, out, calls = cli_read(argv=["instagram", "read", PHOTO_URL, "--download", str(directory)],
                                state="mixed")
    assert code == 0
    media = out["items"][0]["raw"]["media"]
    assert [m["type"] for m in media] == ["video", "image"]
    paths = [Path(m["path"]) for m in media]
    batch = paths[0].parent
    assert batch.parent == directory
    assert paths == [batch / f"{IDENTITY}-1.mp4", batch / f"{IDENTITY}-2.jpg"]
    assert set(batch.iterdir()) == set(paths)
    assert all(path.read_bytes() == b"media file" for path in paths)
    assert calls[2:] == [("download", path.name) for path in paths]


@pytest.mark.parametrize(("response", "expected"), [("429 text/html", "rate_limited"), ("404 text/html", "not_found")])
def test_download_failure_leaves_no_partial_files(cli_read, tmp_path, response, expected):
    code, out, _ = cli_read(argv=["instagram", "read", PHOTO_URL, "--download", str(tmp_path)],
                            state="mixed", download_error=response)
    assert code == 1 and out["error"]["code"] == expected and out["items"] == []
    assert list(tmp_path.iterdir()) == []


def test_named_check(cli_read):
    code, out, calls = cli_read(argv=["check", "instagram"])
    assert code == 0 and out["meta"]["sources"] == {"instagram": "ok"}
    assert out["items"][0]["raw"] == {"media_count": 1}
    assert [stage for stage, _ in calls] == ["metadata", "fastdl"]


def test_caption_keeps_nested_instagram_quote(cli_read):
    answer = PHOTO.replace(b"The sounds of Earth have traveled nearly a light-day away.",
                           b'I saw this on Instagram: &quot;hello&quot;')
    code, out, _ = cli_read(answer=(200, answer))
    assert code == 0 and out["items"][0]["text"].startswith('I saw this on Instagram: "hello"')


def test_failed_batch_publish_preserves_existing_downloads(cli_read, tmp_path, monkeypatch):
    existing = tmp_path / f"{IDENTITY}-earlier"
    existing.mkdir()
    earlier = existing / f"{IDENTITY}-1.mp4"
    earlier.write_bytes(b"previous download")

    def refuse_publish(staged, destination):
        assert set(path.name for path in staged.iterdir()) == {f"{IDENTITY}-1.mp4", f"{IDENTITY}-2.jpg"}
        assert destination.parent == tmp_path
        raise OSError(13, "permission denied")

    monkeypatch.setattr(Path, "rename", refuse_publish)
    code, out, _ = cli_read(argv=["instagram", "read", PHOTO_URL, "--download", str(tmp_path)],
                            state="mixed")
    assert code == 1 and out["error"]["code"] == "upstream_error" and out["items"] == []
    assert list(tmp_path.iterdir()) == [existing]
    assert earlier.read_bytes() == b"previous download"


def test_interrupted_browser_propagates_cancellation_even_if_cleanup_fails(cli_read):
    with pytest.raises(KeyboardInterrupt):
        cli_read(browser_error=KeyboardInterrupt(), cleanup_error=True)


@pytest.mark.parametrize("named_in", ["twitter:title", "og:description"])
def test_post_whose_permalink_names_no_account(cli_read, named_in):
    # Instagram's og:url for this post is /p/<code>/ with no handle; the handle is in twitter:title
    # and og:description. Either one alone is enough.
    answer = NO_HANDLE
    if named_in == "og:description":
        answer = answer.replace(b'name="twitter:title"', b'name="twitter:other"')
    else:
        answer = answer.replace(b"- archetype.concept on", b"on")
    code, out, calls = cli_read(argv=["instagram", "read", f"https://www.instagram.com/reel/{NO_HANDLE_ID}/"],
                                answer=(200, answer))
    assert code == 0 and out["ok"], out
    assert calls[0] == ("metadata", f"https://www.instagram.com/reel/{NO_HANDLE_ID}/")
    post, = out["items"]
    assert post["id"] == NO_HANDLE_ID and post["author"] == "archetype.concept"
    assert post["url"] == calls[1][1]["url"] == f"https://www.instagram.com/p/{NO_HANDLE_ID}/"
    assert post["text"].startswith("Lately I\u2019ve been really liking fitted shirts.")


@pytest.mark.parametrize(("answer", "expected"), [
    (NO_HANDLE.replace(b'name="twitter:title"', b'name="twitter:other"').replace(b"- archetype.concept on", b"on"),
     "upstream_error"),
    (NO_HANDLE.replace(NO_HANDLE_ID.encode(), b"DfSXWd8ARv5"), "url_mismatch"),
])
def test_post_without_handle_or_matching_code_fails(cli_read, answer, expected):
    url = f"https://www.instagram.com/p/{NO_HANDLE_ID}/"
    code, out, calls = cli_read(argv=["instagram", "read", url], answer=(200, answer))
    assert code == 1 and out["error"]["code"] == expected and out["items"] == []
    assert calls == [("metadata", url)]


def test_fastdl_lookup_does_not_wait_for_the_load_event():
    # Live 2026-12-09: FastDL's load event passed the 15 s limit on 2 of 6 lookups; the form was ready in under 2 s.
    script = ig.SCRIPT.read_text(encoding="utf-8")
    assert 'page.goto("https://fastdl.app/en", { timeout: 15000, waitUntil: "domcontentloaded" })' in script


def test_brief_prints_the_caption_once(cli_read):
    code, out, _ = cli_read(argv=["instagram", "read", PHOTO_URL, "--brief"])
    [post] = out["items"]
    assert code == 0 and post["text"].startswith("The sounds of Earth") and "title" not in post
