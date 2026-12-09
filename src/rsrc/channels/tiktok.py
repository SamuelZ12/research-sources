"""`rsrc tiktok`: search and video reads through the TikTok login in Ego Lite.

Each command runs `tiktok_page.js` through `ego-browser nodejs`: one TikTok page in a throwaway
task space, TikTok's own API answers back on one `RSRC_TIKTOK <json>` line. This module maps them.

Search reads the answers the search page requests itself: a bare in-page request for the same
route came back empty (tested 2026-12-07). A read loads /explore and fetches the video's details
and comments in that page, because the video page itself answered HTTP 403 in a signed-in session.
The caption file comes from TikTok's CDN in one plain request from here.
"""

import argparse
import json
import math
import os
import re
import secrets
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from rsrc import checks, ego, http, proc
from rsrc import envelope as env
from rsrc.channels import youtube_original as captions
from rsrc.channels.reddit import CLEANUP, output_tail, result_line

CHANNEL = "tiktok"
BACKEND = "ego-browser"
CAPTION_BACKEND = "tiktok-caption"
SOURCE = "tiktok"
BASE = "https://www.tiktok.com"
SCRIPT = Path(__file__).with_name("tiktok_page.js")
MARKER = "RSRC_TIKTOK "
TIMEOUT = 120
PACE_MS = 1500
MAX_PAGES = 3
DEFAULT_LIMIT = 12
MAX_LIMIT = 36
COMMENT_PAGE = 20
DEFAULT_COMMENTS = 20
MAX_COMMENTS = 100
DEFAULT_WORDS = 5000
MAX_WORDS = 40000
MAX_CAPTION = 4 * 1024 * 1024
CAPTION_HEADERS = {"Accept-Encoding": "identity", "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                                 "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
                   "Referer": BASE + "/"}
# TikTok's status codes for a video that is gone or private. Not yet seen live.
MISSING_CODES = frozenset({10204, 10216, 10222})
STATS = (("views", "playCount"), ("likes", "diggCount"), ("comments", "commentCount"),
         ("shares", "shareCount"), ("saves", "collectCount"))
SIGN_IN = "sign in to TikTok in Ego Lite, then rerun"


def missing_browser():
    command = ego.download_command()
    if command:
        return f"ego-browser not found; install Ego Lite ({command}), keep it running and " + SIGN_IN
    return f"ego-browser not found. TikTok needs Ego Lite, which is not available on {ego.system()}"


# Checked in order: the first fact that holds names the error. A rate limit or block stops TikTok
# for the session, so those come before anything that would only describe the answer.
RULES = (
    ("rate_limited", "rate_limited", "TikTok rate-limited the session at {what}; stop TikTok for this session"),
    ("blocked", "blocked", "TikTok showed a captcha or verification page, or refused {what} (HTTP 403); "
                           "stop TikTok for this session"),
    ("signed_out", "auth_failed", "Ego Lite is not signed in to TikTok; " + SIGN_IN),
    ("missing", "not_found", "TikTok says the video does not exist or is private"),
    ("unrecognized", "upstream_error", "TikTok answered {what} in a shape rsrc does not recognize "
                                       "(HTTP {status}, status_code {code}); the page may have changed"),
)

_ID = re.compile(r"\d{10,25}")
_VIDEO_PATH = re.compile(r"/@[^/]+/video/(\d{10,25})/?")
_MOBILE_PATH = re.compile(r"/v/(\d{10,25})\.html")
_HOSTS = ("tiktok.com", "www.tiktok.com", "m.tiktok.com")
_SHORT_HOSTS = ("vm.tiktok.com", "vt.tiktok.com")


def register(subparsers) -> None:
    parser = subparsers.add_parser("tiktok", help="TikTok search and videos, through the TikTok login in Ego Lite")
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)

    search = actions.add_parser("search", help="search videos")
    search.add_argument("query", metavar="QUERY")
    search.add_argument("--limit", type=int, default=DEFAULT_LIMIT,
                        help=f"videos, 1-{MAX_LIMIT} (default {DEFAULT_LIMIT})")
    search.add_argument("--since", type=_date, metavar="YYYY-MM-DD",
                        help="drop videos published before this day (UTC); default: no date filter")
    search.set_defaults(run=run_search, action="search")

    read = actions.add_parser("read", help="one video: details, transcript and top-level comments")
    read.add_argument("video", metavar="URL_OR_ID", help="tiktok.com/@user/video/ID URL or the numeric ID")
    read.add_argument("--comments", type=int, default=DEFAULT_COMMENTS,
                      help=f"top-level comments, 0-{MAX_COMMENTS} (default {DEFAULT_COMMENTS})")
    read.add_argument("--words", type=int, default=DEFAULT_WORDS,
                      help=f"transcript words returned, 1-{MAX_WORDS} (default {DEFAULT_WORDS})")
    read.set_defaults(run=run_read, action="read")


def _date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD date: {value}") from None


# --- runs ------------------------------------------------------------------------

def run_search(args, ctx) -> dict:
    input_ = {"query": args.query, "limit": args.limit, "since": args.since.isoformat() if args.since else None}
    if not args.query.strip():
        return env.usage(CHANNEL, "search", "QUERY must not be empty")
    if not 1 <= args.limit <= MAX_LIMIT:
        return env.usage(CHANNEL, "search", f"--limit must be between 1 and {MAX_LIMIT}, got {args.limit}")
    url = f"{BASE}/search/video?{urlencode({'q': args.query})}"
    page, failure, attempt = _load(ctx, {"action": "search", "url": url, "limit": args.limit, "max_pages": MAX_PAGES})
    meta = {"attempts": [attempt], "notes": []}
    if failure:
        return env.envelope(CHANNEL, "search", input_, BACKEND, meta=meta, error=env.error(*failure))
    answers = page.get("search") or []
    records, error = [], None
    for answer in answers:
        error = classify(page, answer, "search")
        if error:
            break
        records.extend(answer["body"].get("item_list") or [])
    if not answers:
        error = classify(page, what="the search page") or (
            "upstream_error", "TikTok's search page sent no search request within 15 s; the page may have changed")

    since = _midnight(args.since) if args.since else None
    items, seen, old, unreadable = [], set(), 0, 0
    for record in records:
        if isinstance(record, dict) and record.get("isAd") is True:
            continue
        item = video_item(record) if isinstance(record, dict) else None
        if item is None:
            unreadable += 1
        elif item["id"] not in seen:
            seen.add(item["id"])
            created = record.get("createTime")
            if since is not None and _is_int(created) and created < since:
                old += 1
            else:
                items.append(item)
    if unreadable and not items and not old and not error:
        error = ("upstream_error", "TikTok sent search results rsrc could not read; the page may have changed")
    items = items[:args.limit]
    if old:
        meta["notes"].append(f"{old} video(s) published before --since dropped")
    if unreadable:
        meta["notes"].append(f"{unreadable} result(s) without a video ID or author skipped")
    if answers and not error and len(items) < args.limit:
        # Otherwise the page had enough results and the notes above say where they went.
        why = ("TikTok loaded no more results after a scroll" if page.get("stalled")
               else "TikTok has no more results" if not answers[-1]["body"].get("has_more")
               else f"stopped after {MAX_PAGES} result pages" if len(answers) >= MAX_PAGES else None)
        if why:
            meta["notes"].append(f"{len(items)} of --limit {args.limit}: {why}")
    if error:
        attempt["outcome"] = error[0]
    return env.envelope(CHANNEL, "search", input_, BACKEND, items, meta=meta,
                        error=env.error(*error) if error else None)


def run_read(args, ctx) -> dict:
    input_ = {"video": args.video, "comments": args.comments, "words": args.words}
    if not 0 <= args.comments <= MAX_COMMENTS:
        return env.usage(CHANNEL, "read", f"--comments must be between 0 and {MAX_COMMENTS}, got {args.comments}")
    if not 1 <= args.words <= MAX_WORDS:
        return env.usage(CHANNEL, "read", f"--words must be between 1 and {MAX_WORDS}, got {args.words}")
    video_id, problem = parse_video(args.video)
    if problem:
        return env.usage(CHANNEL, "read", problem)
    requests = math.ceil(args.comments / COMMENT_PAGE) + 1 if args.comments else 0
    page, failure, attempt = _load(ctx, {"action": "read", "id": video_id, "comments": args.comments,
                                         "comment_page": COMMENT_PAGE, "comment_requests": requests})
    meta = {"attempts": [attempt], "notes": [], "rejected": []}

    def fail(code, message):
        attempt["outcome"] = code
        return env.envelope(CHANNEL, "read", input_, BACKEND, meta=meta, error=env.error(code, message))

    if failure:
        return env.envelope(CHANNEL, "read", input_, BACKEND, meta=meta, error=env.error(*failure))
    detail = page.get("detail")
    error = (classify(page, detail, "detail") if detail is not None else
             classify(page, what="the explore page") or ("upstream_error", "Ego Lite returned no video details"))
    if error:
        return fail(*error)
    record = detail["body"]["itemInfo"]["itemStruct"]
    video = video_item(record)
    if video is None:
        return fail("upstream_error", "TikTok's video details have no video ID or author; the page may have changed")
    if video["id"] != video_id:
        meta["rejected"].append({"url": video["url"], "reason": "url_mismatch"})
        return fail("url_mismatch", f"asked for video {video_id}, TikTok returned {video['id']}")

    answers = page.get("comments") or []
    comments, seen, unreadable, elsewhere = [], set(), 0, 0
    for answer in answers:
        error = classify(page, answer, "comments")
        if error:
            break
        for row in answer["body"].get("comments") or []:
            if isinstance(row, dict) and row.get("aweme_id") not in (None, video_id):
                elsewhere += 1
                continue
            item = comment_item(row, video) if isinstance(row, dict) else None
            if item is None:
                unreadable += 1
            elif item["id"] not in seen:
                seen.add(item["id"])
                comments.append(item)
    if (unreadable or elsewhere) and not comments and not error:
        error = ("upstream_error", "TikTok sent comments rsrc could not read; the page may have changed")
    if elsewhere:
        meta["notes"].append(f"{elsewhere} comment(s) naming another video dropped")
    comments = comments[:args.comments]
    if answers and not error and len(comments) < args.comments:
        why = ("TikTok listed no more top-level comments" if not answers[-1]["body"].get("has_more")
               else f"stopped after {len(answers)} comment requests" if len(answers) >= requests
               else "TikTok sent no new comment cursor")
        meta["notes"].append(f"{len(comments)} of --comments {args.comments}: {why}")

    video["raw"]["transcript"] = _transcript(ctx, record, args.words, meta, skip=error is not None)
    if error:
        attempt["outcome"] = error[0]
    return env.envelope(CHANNEL, "read", input_, BACKEND, [video, *comments], meta=meta,
                        error=env.error(*error) if error else None)


def probe(ctx) -> tuple[dict, tuple[str, str] | None]:
    """For `rsrc check tiktok`: one /explore load and the account check in it. Returns the attempt
    and (code, message) unless Ego Lite is signed in to TikTok."""
    page, failure, attempt = _load(ctx, {"action": "check"})
    if not failure:
        failure = classify(page, what="the account check")
        attempt["outcome"] = failure[0] if failure else "ok"
    return attempt, failure


# --- classification --------------------------------------------------------------

def classify(page: dict, answer: dict | None = None, kind: str | None = None,
             what: str = "the page") -> tuple[str, str] | None:
    """The one (code, message) for the page's state and one API answer of `kind` (a key of
    ANSWERS), or None when the answer reads.

    Without an answer it judges the page alone: its document status, the account check, and whether
    it showed a captcha."""
    statuses = {page.get("status"), page.get("account_status")}
    body, code = None, None
    if answer is not None:
        shape, what, can_be_missing = ANSWERS[kind]
        statuses.add(answer.get("status"))
        body = answer.get("body")
        code = status_code(body)
    shown = answer if answer is not None else page
    facts = {
        "rate_limited": 429 in statuses,
        # A captcha seen while the account check came back unread is a block, not an unread answer.
        "blocked": shown.get("blocked") is True or 403 in statuses or (
            page.get("blocked") is True and page.get("signed_in") is not True),
        "signed_out": page.get("signed_in") is False or 401 in statuses,
        "missing": answer is not None and can_be_missing and (code in MISSING_CODES or answer.get("status") == 404),
        "unrecognized": page.get("signed_in") is not True or answer is None and _failed(page.get("status")) or answer is not None and not (
            answer.get("status") == 200 and code == 0 and shape(body)),
    }
    status = answer.get("status") if answer is not None else page.get("account_status")
    for fact, error, message in RULES:
        if facts[fact]:
            return error, message.format(what=what, status=status, code=code)
    return None


def _failed(status) -> bool:
    return isinstance(status, int) and status >= 400


def status_code(body) -> int | None:
    """TikTok's status code: the nonzero one of `statusCode` and `status_code`, else 0. None when
    neither is there or one is not an integer. TikTok may send both and leave one at 0: a missing
    video answered statusCode 10204 beside status_code 0 (2026-12-07)."""
    if not isinstance(body, dict):
        return None
    codes = [body[key] for key in ("statusCode", "status_code") if key in body]
    if not codes or not all(_is_int(code) for code in codes):
        return None
    return next((code for code in codes if code), 0)


def _search_shape(body: dict) -> bool:
    return isinstance(body.get("item_list"), list) or ("item_list" not in body and body.get("has_more") == 0)


def _detail_shape(body: dict) -> bool:
    info = body.get("itemInfo")
    return isinstance(info, dict) and isinstance(info.get("itemStruct"), dict)


def _comments_shape(body: dict) -> bool:
    rows = body.get("comments")
    return isinstance(rows, list) or (rows is None and body.get("has_more") == 0)


# Each API answer: its expected shape, how messages name it, and whether it can say a video is missing.
ANSWERS = {
    "search": (_search_shape, "the search", False),
    "detail": (_detail_shape, "the video details", True),
    "comments": (_comments_shape, "the comments", False),
}


# --- items -----------------------------------------------------------------------

def parse_video(value: str) -> tuple[str | None, str | None]:
    """(video ID, None), or (None, the usage message)."""
    value = value.strip()
    if _ID.fullmatch(value):
        return value, None
    try:
        parts = urlsplit(value)
    except ValueError:
        parts = None
    if parts and parts.scheme in ("http", "https"):
        host = parts.netloc.lower()
        if host in _SHORT_HOSTS or (host in _HOSTS and parts.path.startswith("/t/")):
            return None, ("a TikTok short link names no video; open it in a browser and pass the full "
                          "tiktok.com/@user/video/ID URL it lands on")
        match = host in _HOSTS and (_VIDEO_PATH.fullmatch(parts.path) or _MOBILE_PATH.fullmatch(parts.path))
        if match:
            return match[1], None
    return None, f"expected a TikTok video URL (https://www.tiktok.com/@user/video/ID) or a numeric video ID, got {value!r}"


def video_item(record: dict) -> dict | None:
    """A search result or the video of a read; None without a numeric ID and an author handle."""
    video_id, author = record.get("id"), record.get("author")
    handle = author.get("uniqueId") if isinstance(author, dict) else None
    if not isinstance(video_id, str) or not _ID.fullmatch(video_id) or not _text(handle):
        return None
    video = record.get("video") if isinstance(record.get("video"), dict) else {}
    duration = video.get("duration")
    return env.item(
        id=video_id,
        url=f"{BASE}/@{handle}/video/{video_id}",
        author=handle,
        published_at=_utc(record.get("createTime")),
        text=_text(record.get("desc")),
        source=SOURCE,
        engagement=_engagement(record),
        raw={"kind": "video", "nickname": _text(author.get("nickname")), "verified": author.get("verified") is True,
             "duration": duration if _is_int(duration) else None, "language": _text(record.get("textLanguage")),
             "captions": bool(_tracks(record))},
    )


def comment_item(record: dict, video: dict) -> dict | None:
    """A top-level comment. TikTok has no comment link, so its `url` is the video's."""
    cid, user = record.get("cid"), record.get("user")
    if not isinstance(cid, str) or not cid.isdigit():
        return None
    user = user if isinstance(user, dict) else {}
    likes, replies = record.get("digg_count"), record.get("reply_comment_total")
    return env.item(
        id=cid,
        url=video["url"],
        author=_text(user.get("unique_id")),
        published_at=_utc(record.get("create_time")),
        text=_text(record.get("text")),
        source=SOURCE,
        engagement={"likes": likes} if _is_int(likes) else None,
        raw={"kind": "comment", "video_id": video["id"], "nickname": _text(user.get("nickname")),
             "reply_count": replies if _is_int(replies) else None},
    )


def _engagement(record: dict) -> dict | None:
    """Counts from `statsV2` (exact, as strings), else from `stats` (rounded integers)."""
    exact = record.get("statsV2") if isinstance(record.get("statsV2"), dict) else {}
    rounded = record.get("stats") if isinstance(record.get("stats"), dict) else {}
    counts = {}
    for name, key in STATS:
        value = exact.get(key)
        if isinstance(value, str) and value.isdigit():
            counts[name] = int(value)
        elif _is_int(rounded.get(key)):
            counts[name] = rounded[key]
    return counts or None


# --- transcript ------------------------------------------------------------------

def _tracks(record: dict) -> list[dict]:
    video = record.get("video") if isinstance(record.get("video"), dict) else {}
    rows = video.get("subtitleInfos")
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get("Url"), str)
            and row["Url"].startswith("https://")] if isinstance(rows, list) else []


def caption_track(record: dict) -> dict | None:
    """The speech-recognition track in the video's own language, else the first speech-recognition
    track, else the first track. TikTok names tracks with three-letter codes (eng-US) and the
    video's language with two (en), so the match is on the leading letters."""
    tracks = _tracks(record)
    spoken = [row for row in tracks if row.get("Source") == "ASR"]
    language = record.get("textLanguage")
    own = [row for row in spoken if isinstance(language, str) and language not in ("", "un")
           and str(row.get("LanguageCodeName", "")).lower().startswith(language.lower())]
    return next(iter(own + spoken + tracks), None)


def _transcript(ctx, record: dict, words: int, meta: dict, *, skip: bool) -> dict:
    """The video's `raw.transcript`, shaped like `youtube read`'s with the text added. A missing or
    refused caption file leaves the read intact: the status and a note say why."""
    transcript = {"status": None, "source": None, "language": None, "track": None, "words": 0,
                  "truncated": False, "text": None}
    if skip:
        transcript["status"] = "not_fetched"
        return transcript
    track = caption_track(record)
    if track is None:
        transcript["status"] = "no_captions"
        meta["notes"].append("no transcript: no_captions")
        return transcript
    source = _text(track.get("Source")) or "unknown"
    language = _text(track.get("LanguageCodeName"))
    transcript.update(source=f"tiktok-{source.lower()}", language=language, track=language)
    started = time.monotonic()
    transport = _caption_transport if ctx.transport is http.urllib_transport else ctx.transport
    client = http.Client(min_interval=0, max_requests=1, transport=transport)
    status, data, outcome = None, b"", "upstream_error"
    try:
        status, data = client.request("GET", track["Url"], CAPTION_HEADERS)
    except http.HttpError as exc:
        outcome = exc.code
    except ValueError:  # an address urllib cannot parse
        pass
    refused = status in (401, 403, 429)
    if status is not None:
        outcome = ("rate_limited" if status == 429 else "blocked" if refused
                   else "upstream_error" if status != 200 else "ok")
    meta["attempts"].append(env.attempt(CAPTION_BACKEND, outcome, 1, env.elapsed_ms(started)))
    if outcome != "ok":
        problem = "caption_refused" if refused else "caption_fetch_failed"
    elif len(data) > MAX_CAPTION:
        problem = "caption_too_large"
    else:
        text = data.decode("utf-8-sig", errors="replace")
        problem = None if re.match(r"WEBVTT(?:[ \t\r\n]|$)", text) else "invalid_caption_file"
    if not problem:
        body, spoken = captions.timed_transcript(captions.caption_cues(text, scrolling=False), words)
        problem = None if spoken else "transcript_empty"
    if problem:
        transcript["status"] = problem
        meta["notes"].append(f"no transcript: {problem}" + (f" (HTTP {status})" if status not in (None, 200) else ""))
        return transcript
    cut = spoken > words
    if cut:
        meta["notes"].append(f"transcript cut to {words} of {spoken} words (--words)")
    transcript.update(status="partial" if cut else "ok", words=min(spoken, words), truncated=cut, text=body)
    return transcript


def _caption_transport(method, url, headers, body):
    """One request that follows no redirect and reads at most one byte past MAX_CAPTION."""
    return http.single_hop_response(method, url, headers, body, limit=MAX_CAPTION + 1)


# --- Ego -------------------------------------------------------------------------

def _load(ctx, request: dict) -> tuple[dict | None, tuple[str, str] | None, dict]:
    """(page JSON, None, attempt) or (None, (code, message), attempt)."""
    space = f"rsrc tiktok {os.getpid()}-{secrets.token_hex(8)}"
    inputs = {**request, "space": space, "pace_ms": PACE_MS, "block_markers": list(checks.BLOCK_MARKERS)}
    code = f"const INPUT = {json.dumps(inputs)};\n" + SCRIPT.read_text(encoding="utf-8")
    runner = ctx.runner or proc.run
    started = time.monotonic()
    try:
        result = runner(["ego-browser", "nodejs", "-e", code], TIMEOUT)
    except KeyboardInterrupt:
        _cleanup(runner, space)
        raise
    except proc.Missing:
        return None, ("config", missing_browser()), \
            env.attempt(BACKEND, "config")
    except proc.Timeout:
        _cleanup(runner, space)
        return None, ("timeout", f"ego-browser did not finish within {TIMEOUT} s"), \
            env.attempt(BACKEND, "timeout", ms=env.elapsed_ms(started))
    ms = env.elapsed_ms(started)
    if result.code:
        _cleanup(runner, space)
    line = result_line(result, MARKER)
    try:
        page = json.loads(line[len(MARKER):]) if line is not None else None
    except ValueError:
        page = None
    if result.code or not isinstance(page, dict):
        tail = output_tail(result, MARKER)
        message = f"ego-browser exited with code {result.code}" if result.code else "ego-browser printed no result"
        return None, ("upstream_error", f"{message}: {tail}" if tail else message), \
            env.attempt(BACKEND, "upstream_error", ms=ms)
    return page, None, env.attempt(BACKEND, "ok", page.get("requests"), ms)


def _cleanup(runner, space: str) -> None:
    code = f"const INPUT = {json.dumps({'space': space})};\n" + CLEANUP.read_text(encoding="utf-8")
    try:
        runner(["ego-browser", "nodejs", "-e", code], 15)
    except (proc.Missing, proc.Timeout, OSError):
        pass  # Best-effort cleanup; keep the original failure.


# --- values ----------------------------------------------------------------------

def _text(value) -> str | None:
    return value if isinstance(value, str) and value else None


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _midnight(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())


def _utc(seconds) -> str | None:
    if not _is_int(seconds):
        return None
    try:
        return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None
