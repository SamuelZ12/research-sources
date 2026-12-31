"""Search Instagram and read public posts with FastDL media."""

import json
import os
import re
import secrets
import time
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from rsrc import checks, ego, http, proc
from rsrc import envelope as env
from rsrc.channels import instagram_session as session
from rsrc.channels.reddit import CLEANUP, result_line

PUBLIC = "instagram-public"
FASTDL = "instagram-fastdl"
DOWNLOAD = "instagram-download"
SCRIPT = Path(__file__).with_name("instagram_page.js")
MARKER = "RSRC_INSTAGRAM "
BROWSER_TIMEOUT = 60
DOWNLOAD_TIMEOUT = 180
MAX_BYTES = 512 * 1024 * 1024
MEDIA_TYPES = {".mp4": "video", ".jpg": "image", ".jpeg": "image",
               ".png": "image", ".webp": "image"}
POST_PATH = re.compile(
    r"/(?:(?!share/)(?P<handle>[\w.]+)/(?=(?:reel|p)/))?"
    r"(?P<kind>reels?|p|tv|video)/(?P<id>[\w-]+)/?", re.ASCII
)
# The public preview uses no session, so signing in to Ego Lite cannot get past Instagram's wall.
NO_LOGIN = "The public read never uses the Ego Lite login, so signing in there changes nothing."
# Where a post page names its account when og:url does not (seen 2026-12-09):
# twitter:title "ARCHETYPE (@archetype.concept) • Instagram video" and
# og:description "568 likes, 3 comments - archetype.concept on November 3, 2026: ...".
HANDLE_FIELDS = (
    ("twitter:title", re.compile(r".*\(@(?P<handle>[\w.]+)\) \u2022 Instagram\b", re.S | re.ASCII)),
    ("og:description", re.compile(r"(?:[\d.,]+[KMB]? likes?, [\d.,]+[KMB]? comments? - )?"
                                  r"(?P<handle>[\w.]+) on [A-Z][a-z]+ \d{1,2}, \d{4}:", re.ASCII)),
)


class Failure(http.HttpError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def target(value):
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    if url.scheme in ("http", "https") and url.netloc.lower() in ("instagram.com", "www.instagram.com"):
        return POST_PATH.fullmatch(url.path)
    return None


def register(subparsers):
    parser = subparsers.add_parser("instagram", help="search Instagram and read posts, media and comments")
    actions = parser.add_subparsers(dest="action", required=True)
    search = actions.add_parser("search", help="search posts and reels through the Instagram login in Ego Lite")
    search.add_argument("query", metavar="QUERY")
    search.add_argument("--limit", type=int, default=24, help="posts, 1-48 (default 24)")
    search.add_argument("--since", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="drop posts published before this day (UTC)")
    search.set_defaults(run=session.search)
    read = actions.add_parser("read", help="read a public post and its media")
    read.add_argument("url")
    read.add_argument("--download", type=Path, metavar="DIR", help="save the media to DIR")
    read.add_argument("--comments", type=int, help="top-level comments, 0-100 (default: try 20 if signed in to "
                        "Instagram in Ego Lite; 0 skips the login)")
    read.set_defaults(run=run)


class PostPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.og = {}
        self.title = ""
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            attrs = dict(attrs)
            name = attrs.get("property") or attrs.get("name") or ""
            if name.startswith("og:") or name == "twitter:title":
                self.og.setdefault(name, attrs.get("content") or "")
        elif tag == "title":
            self.in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title += data


def _metadata(ctx, url, identity):
    transport = http.single_hop_transport if ctx.transport is http.urllib_transport else ctx.transport
    client = http.Client(min_interval=1, max_requests=1, transport=transport)
    status, headers, body = client.request_with_headers("GET", url, {"User-Agent": "facebookexternalhit/1.1"})
    if status == 401:
        raise http.Blocked("Instagram asked this logged-out request for a login (HTTP 401). " + NO_LOGIN)
    http.raise_refusal(status, b"", "Instagram")
    if 300 <= status < 400:
        location = urlsplit(headers.get("Location", ""))
        if location.path.rstrip("/") == "/accounts/login":
            if "is_from_rle" in parse_qs(location.query, keep_blank_values=True):
                raise http.RateLimited("Instagram redirected to a rate-limit login page. Wait before retrying.")
            raise http.Blocked("Instagram redirected this logged-out request to its login page. " + NO_LOGIN)
        raise http.Blocked("Instagram redirected the public post request.")
    if status in (404, 410):
        raise http.NotFound(f"Instagram does not have a public post at this address (HTTP {status}).")
    if status != 200:
        raise http.HttpError(f"Instagram returned HTTP {status}.")

    text = body.decode("utf-8", "replace")
    page = PostPage()
    page.feed(text)
    page.close()
    canonical = target(page.og.get("og:url", ""))
    handle = canonical and (canonical["handle"] or _handle(page.og))
    if checks.is_block_page(page.title, ""):
        raise http.Blocked("Instagram showed a block or login page.")
    if not handle or "og:title" not in page.og:
        if re.match(r"(?:log in|login|sign in)\b", page.title.strip(), re.I):
            raise http.Blocked("Instagram answered this logged-out request with its login page. " + NO_LOGIN)
        # Instagram answers a missing post with HTTP 200 and its error page (seen 2026-12-08).
        if '"pageID":"httpErrorPage"' in text:
            raise http.NotFound("Instagram does not have a public post at this address (error page).")
        raise http.HttpError("Instagram returned no readable post metadata.")

    permalink = f"https://www.instagram.com{canonical[0].rstrip('/')}/"
    _, rejected = checks.screen_read(env.item(id=canonical["id"], url=permalink), identity)
    if rejected:
        raise Failure("url_mismatch", "Instagram returned metadata for a different post.")
    title = page.og["og:title"].strip()
    wrapped = re.fullmatch(r'.+? on Instagram: "(.*)"', title, re.S)
    caption = wrapped[1].strip() if wrapped else title
    if not wrapped and title.endswith(" on Instagram"):
        caption = ""
    return env.item(id=identity, url=permalink, author=handle, title=caption or None,
                    text=caption or None, source="instagram", raw={
                        "thumbnail": page.og.get("og:image") or None,
                        "description": page.og.get("og:description") or None,
                    })


def _handle(og):
    for field, pattern in HANDLE_FIELDS:
        match = pattern.match(og.get(field, ""))
        if match:
            return match["handle"]
    return None


def _ego(runner, script, inputs, timeout, environ):
    code = ego.script(inputs, script.read_text(encoding="utf-8"), environ)
    return runner(["ego-browser", "nodejs", "-e", code], timeout)


def _cleanup(runner, inputs, environ):
    try:
        result = _ego(runner, CLEANUP, {"space": inputs["space"]}, 15, environ)
    except (proc.Missing, proc.Timeout, OSError) as exc:
        raise http.HttpError("Ego Lite did not confirm task-space cleanup.") from exc
    if result.code:
        raise http.HttpError("Ego Lite did not finish the Instagram task space.")


def missing_browser():
    command = ego.download_command()
    if command:
        return f"ego-browser not found. Install Ego Lite ({command}) and keep it running."
    return f"ego-browser not found. Instagram reads need Ego Lite, which is not available on {ego.system()}."


def _fastdl(ctx, url):
    runner = ctx.runner or proc.run
    inputs = {"url": url, "space": f"rsrc instagram {os.getpid()}-{secrets.token_hex(8)}",
              "block_markers": checks.BLOCK_MARKERS}
    try:
        result = _ego(runner, SCRIPT, inputs, BROWSER_TIMEOUT, ctx.environ)
    except proc.Missing as exc:
        raise Failure("config", missing_browser()) from exc
    except KeyboardInterrupt as exc:
        try:
            _cleanup(runner, inputs, ctx.environ)
        except http.HttpError as cleanup_error:
            raise exc from cleanup_error
        raise
    except proc.Timeout as exc:
        _cleanup(runner, inputs, ctx.environ)
        raise Failure("timeout", "Ego Lite did not finish the FastDL lookup in time.") from exc
    if result.code:
        _cleanup(runner, inputs, ctx.environ)
        raise http.HttpError(f"Ego Lite could not complete the FastDL lookup (exit {result.code}).")
    line = result_line(result, MARKER)
    try:
        state = json.loads(line[len(MARKER):]) if line else None
    except ValueError as exc:
        raise http.HttpError("Ego Lite printed an invalid FastDL result.") from exc
    if not isinstance(state, dict) or not isinstance(state.get("links"), list):
        raise http.HttpError("Ego Lite printed no readable FastDL result.")

    http.raise_refusal(state.get("status"), b"", "FastDL")
    message = str(state.get("message") or "").lower()
    if "too many requests" in message or "rate limit" in message:
        raise http.RateLimited("FastDL rate-limited the request. Wait before retrying.")
    if state.get("blocked") or any(word in message for word in ("captcha", "restricted access", "access is restricted")):
        raise http.Blocked("FastDL showed a block or verification page.")
    if any(word in message for word in ("private", "not found", "does not contain any files", "no posts found", "no reels found")):
        raise http.NotFound("FastDL reported that the post is private or its media is missing.")
    if message:
        raise http.HttpError("FastDL showed an error for the post.")
    if not state["links"]:
        if state.get("timed_out"):
            raise Failure("timeout", "FastDL did not show media links before the lookup timed out.")
        raise http.HttpError("FastDL did not show any media links.")
    return _media(state["links"])


def _media(links):
    media = []
    seen = set()
    for link in links:
        try:
            url = urlsplit(link) if isinstance(link, str) else urlsplit("")
            if url.scheme != "https" or url.netloc != "media.fastdl.app" or url.path != "/get":
                raise ValueError
            sources = parse_qs(url.query, keep_blank_values=True).get("uri", [])
            if len(sources) != 1:
                raise ValueError
            source = urlsplit(sources[0])
            if source.scheme != "https" or not source.netloc.lower().endswith((".fbcdn.net", ".cdninstagram.com")):
                raise ValueError
            extension = Path(source.path).suffix.lower()
            kind = MEDIA_TYPES[extension]
        except (ValueError, KeyError) as exc:
            raise http.HttpError("FastDL returned an unrecognized media link.") from exc
        if sources[0] not in seen:
            seen.add(sources[0])
            media.append(({"type": kind, "url": link}, extension))
    return media


def _download(ctx, media, directory, identity):
    runner = ctx.runner or proc.run
    try:
        directory = directory.absolute()
        directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=directory, prefix=".rsrc-instagram-") as staging:
            staging = Path(staging)
            for index, (item, extension) in enumerate(media, 1):
                name = f"{identity}-{index}{extension}"
                temporary = staging / name
                result = runner(["curl", "--disable", "--globoff", "--silent", "--fail", "--proto", "=https",
                                 "--max-filesize", str(MAX_BYTES), "--output", str(temporary),
                                 "--write-out", "%{http_code} %{content_type}", "--url", item["url"]],
                                DOWNLOAD_TIMEOUT, file_limit=MAX_BYTES)
                status, _, content_type = result.stdout.strip().partition(" ")
                if status.isdecimal():
                    http.raise_refusal(int(status), b"", "FastDL media")
                if status in ("404", "410"):
                    raise http.NotFound(f"FastDL media is missing (HTTP {status}).")
                if result.code == 63:
                    raise http.HttpError("Instagram media exceeded the 512 MiB download limit.")
                if result.code in (5, 6, 7, 18, 35, 52, 55, 56, 60):
                    raise http.NetworkError(f"Instagram media transfer failed (curl exit {result.code}).")
                if result.code or status != "200":
                    status = status if status.isdecimal() else "unknown"
                    raise http.HttpError(f"FastDL media download failed (HTTP {status}, curl exit {result.code}).")
                content_type = content_type.partition(";")[0].strip().lower()
                if not content_type.startswith(item["type"] + "/") and content_type != "application/octet-stream":
                    raise http.HttpError("FastDL download did not return the expected media type.")
                if not 0 < temporary.stat().st_size <= MAX_BYTES:
                    raise http.HttpError("FastDL download returned an empty or oversized file.")
                item["path"] = name
            batch = directory / staging.name.replace(".rsrc-instagram-", identity + "-", 1)
            staging.rename(batch)
            for item, _ in media:
                item["path"] = str(batch / item["path"])
    except proc.Missing as exc:
        raise Failure("config", "curl is required to download Instagram media.") from exc
    except proc.Timeout as exc:
        raise Failure("timeout", "Instagram media download did not finish in time.") from exc
    except OSError as exc:
        raise http.HttpError(f"Could not save Instagram media in the download directory (errno {exc.errno}).") from exc


def run(args, ctx):
    if args.comments is not None and not 0 <= args.comments <= 100:
        return env.usage("instagram", "read", "--comments must be between 0 and 100")
    match = target(args.url)
    if not match:
        return env.usage("instagram", "read", "Supply an instagram.com post or reel URL. For a /share/ link, "
                         "open it in a browser and pass the full /p/ or /reel/ URL it lands on.")
    identity = match["id"]
    kind = "reel" if match["kind"] in ("reels", "video") else match["kind"]
    url = f"https://www.instagram.com/{kind}/{identity}/"
    attempts, notes, items = [], [], []
    backend, requests = PUBLIC, 1
    started = time.monotonic()
    try:
        item = _metadata(ctx, url, identity)
        attempts.append(env.attempt(backend, "ok", requests, env.elapsed_ms(started)))
        backend, requests, started = FASTDL, None, time.monotonic()
        media = _fastdl(ctx, item["url"])
        item["raw"]["media"] = [row for row, _ in media]
        if args.download is not None:
            attempts.append(env.attempt(backend, "ok", requests, env.elapsed_ms(started)))
            backend, requests, started = DOWNLOAD, None, time.monotonic()
            _download(ctx, media, args.download, identity)
        items.append(item)
        notes.append("FastDL media links expire. Use --download DIR to keep local copies.")
    except http.HttpError as exc:
        error = env.error(exc.code, str(exc))
    else:
        error = None
    attempts.append(env.attempt(backend, error["code"] if error else "ok", requests, env.elapsed_ms(started)))
    if items and args.comments != 0:
        error = session.enrich(ctx, items, args.comments, attempts, notes)
    return env.envelope("instagram", "read", {"url": url, "comments": args.comments}, FASTDL if items else backend, items,
                        error=error, meta={"attempts": attempts, "notes": notes})
