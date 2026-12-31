"""Search and read posts, threads, replies and timelines without login: FxTwitter API
v2; `read` falls back to X's syndication endpoint.

API: https://github.com/FxEmbed/FxEmbed/blob/main/docs/specs/fxtwitter-openapi.json
"""

import json
import re
from datetime import datetime, timezone
from typing import NamedTuple
from urllib.parse import quote, urlencode

from rsrc.html_markdown import destination, fence, label, link
from rsrc.channels.x.record import legacy_media, make_record, media_entry, to_int
from rsrc.channels.x.search import check_status, expand_links
from rsrc.http import DecodeError, HttpError, NetworkError, NotFound
from rsrc.update import installed

FX_API = "https://api.fxtwitter.com/2"
SYNDICATION = "https://cdn.syndication.twimg.com/tweet-result?id={id}&token=a"
# FxTwitter answers 403 to a bare "Mozilla/5.0" from some networks (#19)
HEADERS = {"user-agent": f"rsrc/{installed()} (+https://github.com/SamuelZ12/research-sources)"}
FX_TRIES = 3  # FxTwitter intermittently 404s valid posts
SEARCH_PAGE_MAX = 100  # FxTwitter's `count` limit for /2/search
FEEDS = {"Latest": "latest", "Top": "top"}
POST_URL_RE = re.compile(
    r"(?<![\w-])(?i:(?:x|twitter)\.com)/(?:[^/?#]+/status(?:es)?|i/web/status|(?P<article>(?![iI]/)[^/?#]+/article))"
    r"/(?P<id>\d{2,20})(?=[/?#]|$)",
    re.ASCII,
)
STATUS_URL_PREFIX_RE = re.compile(r"(?:https?://)?(?:[a-z0-9-]+\.)*", re.ASCII | re.IGNORECASE)
ARTICLE_LINK_RE = re.compile(r"(?:x|twitter)\.com/[iI]/article/\d{2,20}(?:[/?#]|$)")
BARE_ID_RE = re.compile(r"^\d{2,20}$", re.ASCII)
THREAD_COUNTER = re.compile(r"(?:^|\s)\(([1-9][0-9]{0,3})/([1-9][0-9]{0,3})\):?$")
TOMBSTONE_LABELS = {"deleted": "post deleted", "suspended": "author suspended", "private": "protected account"}
# Syndication tombstones that mean not_found, as FxTwitter's tombstone reasons do: post deleted,
# author suspended or gone, protected account (English: the request sends no language). Others,
# such as an age-restricted post, do not.
GONE_NOTICE = re.compile(r"\b(?:deleted|suspended|no longer exists|limits who can view)\b", re.IGNORECASE)
# FxTwitter's statuses for a post it cannot show: 404 (missing, or a tombstone) and 401 (protected).
UNAVAILABLE = (401, 404)
FUTURE_POST = "The post ID encodes a creation date in the future according to the system UTC clock"
TIMELINE_PAGE_MAX = 100  # FxTwitter's `count` limit for /2/profile/{handle}/statuses
TIMELINE_MAX = 200  # posts per `x timeline`: about 10 requests
SCREEN_NAME = r"[A-Za-z0-9_]{1,15}"
ACCOUNT_RE = re.compile(rf"^(?:(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter)\.com/)?@?({SCREEN_NAME})"
                        r"(?:/(?:with_replies|media|highlights|articles|about))?/?(?:[?#].*)?$", re.IGNORECASE)
# First path segments of x.com pages that are not accounts.
NOT_ACCOUNTS = frozenset({"i", "home", "explore", "search", "settings", "notifications", "messages",
                          "hashtag", "intent", "share", "compose", "login", "signup", "tos", "privacy"})
ARTICLE_BLOCK_PREFIX = {
    "header-one": "# ",
    "header-two": "## ",
    "header-three": "### ",
    "blockquote": "> ",
    "unordered-list-item": "- ",
    "ordered-list-item": "1. ",
}


def parse_id(arg: str, *, status_only: bool = False) -> str | None:
    match = POST_URL_RE.search(arg)
    if match:
        if not STATUS_URL_PREFIX_RE.fullmatch(arg, 0, match.start()) or (status_only and match.group("article")):
            return None
        return match.group("id")
    return arg if BARE_ID_RE.match(arg) else None


def is_future_post(post_id: str) -> bool:
    # Snowflake IDs place the millisecond timestamp above 22 worker/sequence bits.
    timestamp_ms = (int(post_id) >> 22) + 1288834974657
    return timestamp_ms > datetime.now(timezone.utc).timestamp() * 1000 + 86_400_000


def is_tombstone(status) -> bool:
    return isinstance(status, dict) and status.get("type") == "tombstone"


def tombstone_reason(status, post_id: str) -> str | None:
    if status.get("id") in (None, post_id) and status.get("provider") == "twitter":
        reason = status.get("reason")
        return reason if isinstance(reason, str) and reason else None
    return None


def parse_handle(arg: str) -> str | None:
    """The handle in `handle`, `@handle` or an x.com/twitter.com account URL, without the @."""
    match = ACCOUNT_RE.match(arg.strip())
    if not match or match.group(1).lower() in NOT_ACCOUNTS:
        return None
    return match.group(1)


class Failure(NamedTuple):
    """Why a GET gave no usable JSON object. `reason` is the text shown to the agent; error codes
    and retry rules are decided from `status` (the HTTP status, when the server answered with one
    other than 200) and `network` (no response arrived), never from the text."""

    reason: str
    status: int | None = None
    network: bool = False

    def error(self, what: str, missing: bool = False) -> HttpError:
        """The exception for failing to fetch `what`; `missing` makes a 404 mean it doesn't exist."""
        message = f"{what}: {self.reason}"
        if self.network:
            return NetworkError(message)
        if missing and self.status == 404:
            return NotFound(message)
        return HttpError(message)


def read(client, arg, *, syndication_client=None) -> dict:
    """Try the independent syndication endpoint immediately when FxTwitter reports absence."""
    post_id = parse_id(arg)
    if not post_id:
        message = "not a post URL or ID"
        if ARTICLE_LINK_RE.search(arg):
            message = "This URL contains an article ID. Use `rsrc x read` to read the post that links to the article."
        return {"id": arg, "error": message, "code": "usage"}
    if is_future_post(post_id):
        return {"id": post_id, "code": "not_found", "error": FUTURE_POST}
    url = f"{FX_API}/status/{post_id}"
    data, fx_failure = fx_json(client, url, "status", stop_on_missing=True)
    tombstone = None
    if data:
        status = data["status"]
        if not isinstance(status, dict):
            fx_failure = Failure("unrecognized status")
        elif status.get("type") != "tombstone":
            return status_record(status)
        else:
            tombstone = tombstone_reason(status, post_id)
            fx_failure = Failure("post unavailable", status=404 if tombstone else None)
    data, failure = get_json(syndication_client or client, SYNDICATION.format(id=post_id))
    if data and data.get("id_str"):
        return syndication_record(data)
    notice = syndication_tombstone(data)
    reason = failure.reason if failure else notice or "no post"
    message = f"fxtwitter: {fx_failure.reason}; syndication: {reason}"
    gone = notice is not None and GONE_NOTICE.search(notice)
    if fx_failure.status in UNAVAILABLE and (data == {} or (failure and failure.status == 404) or gone):
        # FxTwitter's 401 is its answer for a protected account's post; a stated reason comes first.
        protected = TOMBSTONE_LABELS["private"] if fx_failure.status == 401 else message
        return {"id": post_id, "code": "not_found",
                "error": TOMBSTONE_LABELS.get(tombstone) or (notice if gone else protected)}
    code = "network_error" if fx_failure.network or (failure and failure.network) else "upstream_error"
    return {"id": post_id, "error": message, "code": code}


def syndication_tombstone(data) -> str | None:
    """X's sentence on a syndication `TweetTombstone`, such as "This post was deleted by the post
    author.", without its trailing link text; None for any other answer."""
    if not isinstance(data, dict) or data.get("__typename") != "TweetTombstone":
        return None
    tombstone = data.get("tombstone") if isinstance(data.get("tombstone"), dict) else {}
    text = tombstone.get("text") if isinstance(tombstone.get("text"), dict) else {}
    sentence = text.get("text") if isinstance(text.get("text"), str) else ""
    return sentence.removesuffix("Learn more").strip() or "post unavailable"


def thread(client, post_id: str, *, syndication_client=None) -> tuple[list[dict], dict | None]:
    if is_future_post(post_id):
        raise NotFound(FUTURE_POST)
    data, failure = fx_json(client, f"{FX_API}/thread/{post_id}", "thread", stop_on_missing=True)
    context, advice = f"fxtwitter thread {post_id}", f"Read it alone with `rsrc x read {post_id}`"
    if failure:
        if failure.status in UNAVAILABLE:
            raise _no_posts(client, post_id, f"{context}: HTTP {failure.status}", advice, syndication_client)
        raise failure.error(context)
    if is_tombstone(data.get("status")):
        raise _no_posts(client, post_id, f"{context}: post unavailable", advice, syndication_client)
    if data.get("code", 200) != 200:
        raise HttpError(f"{context}: unsuccessful thread response")
    return validate_thread(data["thread"], post_id)


def _no_posts(client, post_id: str, context: str, advice: str, syndication_client=None) -> HttpError:
    """The error for a thread or replies answer without posts (a 401, a 404 or a tombstone). `read`
    decides whether the post is missing, since it also asks X's syndication route and can find a post
    FxTwitter lost; `advice` is what to do then."""
    unconfirmed = f"{context}. FxTwitter could not confirm whether the post is missing"
    try:
        post = read(client, post_id, syndication_client=syndication_client)
        # The same check `x read` applies: another post confirms nothing.
        rejected = "error" not in post and str(post["id"]) != post_id
    except (AttributeError, TypeError, ValueError, OverflowError, OSError):
        return HttpError(f"{unconfirmed} (unreadable post record)")
    if "error" not in post:
        if rejected:
            return HttpError(f"{unconfirmed} (the post route returned a different page)")
        return HttpError(f"{context}, but the post exists. {advice}")
    if post["code"] == "not_found":
        return NotFound(f"{post_id}: {post['error']}")
    unconfirmed = f"{unconfirmed} ({post['error']})"
    return NetworkError(unconfirmed) if post["code"] == "network_error" else HttpError(unconfirmed)


def validate_thread(statuses: object, post_id: str) -> tuple[list[dict], dict | None]:
    """Return the validated self-thread and its parent post if FxTwitter included it. FxTwitter puts a
    tombstone first when the thread replies to a deleted or protected post; that is then the parent."""
    if not isinstance(statuses, list):
        raise HttpError("FxTwitter returned an unrecognized thread")
    records, gone = {}, None
    for status in statuses:
        if is_tombstone(status) and not records:
            gone = status
            continue
        status_id = status.get("id") if isinstance(status, dict) else None
        if not isinstance(status_id, str) or not BARE_ID_RE.fullmatch(status_id) or is_tombstone(status):
            raise HttpError("FxTwitter returned a thread entry without a valid post ID")
        if status_id in records:
            raise HttpError(f"FxTwitter repeated post {status_id} in the thread")
        try:
            record = status_record(status)
        except (AttributeError, TypeError, ValueError, OverflowError, OSError) as e:
            raise HttpError(f"FxTwitter returned an unreadable post {status_id} in the thread") from e
        author, parent = record["author"], record["reply_to_id"]
        if not isinstance(author, str) or not author.strip():
            raise HttpError(f"FxTwitter post {status_id} has no thread author")
        if not re.fullmatch(SCREEN_NAME, author):
            raise HttpError(f"FxTwitter post {status_id} has an invalid thread author")
        if parent is not None and not isinstance(parent, str):
            raise HttpError(f"FxTwitter post {status_id} has an invalid reply target")
        if records and parent not in records:
            raise HttpError(f"FxTwitter post {status_id} does not reply to an earlier post in the thread")
        records[status_id] = record
    if post_id not in records:
        raise HttpError(f"FxTwitter's thread does not contain the requested post {post_id}")
    first = next(iter(records.values()))
    if first["reply_to_id"] in records:
        raise HttpError(f"FxTwitter's first post {first['id']} replies within the thread")
    author = records[post_id]["author"].casefold()
    ordered = list(records.values())
    # The author's posts from the last post by anyone else on: a reply to a commenter under the
    # author's own post starts there too.
    start = max((i + 1 for i, record in enumerate(ordered) if record["author"].casefold() != author), default=0)
    if start > list(records).index(post_id):
        raise HttpError(f"FxTwitter post {ordered[start - 1]['id']} has a different author from the requested post")
    ancestors = ordered[:start]
    for parent, child in zip(ancestors, ordered[1:start + 1]):
        if child["reply_to_id"] != parent["id"]:
            raise HttpError(f"FxTwitter post {child['id']} does not reply to the previous ancestor in the thread")
    ancestor_ids = {record["id"] for record in ancestors}
    own = ordered[start:]
    for record in own[1:]:
        if record["reply_to_id"] in ancestor_ids:
            raise HttpError(f"FxTwitter post {record['id']} does not reply to an earlier post by the requested author")
    return own, ancestors[-1] if ancestors else gone


def numbered_thread_total(records: list[dict]) -> int | None:
    previous, total = None, None
    for record in records:
        text = record["text"]
        counter = THREAD_COUNTER.search(text.partition("\n")[0].rstrip()) if isinstance(text, str) else None
        if not counter:
            return None
        part, claimed_total = map(int, counter.groups())
        if part > claimed_total or (previous is not None and (part != previous + 1 or claimed_total != total)):
            return None
        previous, total = part, claimed_total
    return total


class Mismatch(HttpError):
    code = "url_mismatch"


def replies(client, post_id, rank="likes", limit=100):
    """Yield up to `limit` replies and chained replies in FxTwitter's conversation order.

    FxTwitter lists replies after their parents. A reply must link to the post or to an
    accepted reply. A page with new replies but no accepted replies raises Mismatch.

    Stops on a missing or repeated cursor or a page with no new replies. A 404 that outlasts the
    retries raises NotFound only when `read` also finds no such post. FxTwitter's conversation
    lookup can 404 a live post for minutes (2026-12-11: 3 tries in 7 s failed on a post `read`
    returned, then the same call gave 100 replies), so otherwise it is an upstream error.

    Returns the post's reply count when a page with no new replies ended it while the count was
    higher than the replies returned, else None. FxTwitter ends long conversations this way: for
    a post with 983 replies, recency ranking gave pages of 8, 5 and 2, then empty pages, each
    with a new cursor (2026-11-29). A finished conversation also ends on empty pages, so only the
    count tells the two apart. It counts nested and hidden replies, so it is a rough guide.
    """
    seen, cursor, returned, shown = {post_id}, None, 0, None
    linked = {post_id}
    while True:
        params = {"ranking_mode": rank} | ({"cursor": cursor} if cursor else {})
        data, failure = fx_json(client, f"{FX_API}/conversation/{post_id}?{urlencode(params)}", "replies")
        if not data:
            what = f"fxtwitter conversation {post_id}"
            if failure.status in UNAVAILABLE:
                problem = _no_posts(client, post_id, f"{what}: HTTP {failure.status}",
                                    "FxTwitter's reply lookup fails on some posts for a while; rerun later.")
                if not isinstance(problem, NotFound) or failure.status == 401:  # 401: a protected account
                    raise problem
            raise failure.error(what, missing=True)
        # A later page has `"status": null` when FxTwitter's lookup of the post failed; its replies still count.
        if "status" in data and not (cursor and data["status"] is None) and (
                not isinstance(data["status"], dict) or data["status"].get("id") != post_id):
            raise Mismatch(f"FxTwitter returned a different conversation from {post_id}")
        if shown is None and isinstance(data.get("status"), dict):
            shown = data["status"].get("replies")
        seen_before = len(seen)
        accepted = []
        for status in data["replies"]:
            reply_id = status.get("id") if isinstance(status, dict) else None
            if not isinstance(reply_id, str) or not re.fullmatch(r"[0-9]{1,20}", reply_id):
                raise HttpError("FxTwitter returned a reply without a valid post ID")
            if reply_id in seen:
                continue
            record = status_record(status)
            seen.add(reply_id)
            if record["reply_to_id"] in linked:
                linked.add(reply_id)
                accepted.append(record)
        new_replies = len(seen) > seen_before
        if new_replies and not accepted:
            raise Mismatch(f"FxTwitter returned replies that do not identify {post_id} as their parent")
        for record in accepted:
            returned += 1
            yield record
            if returned >= limit:
                return
        next_cursor = (data.get("cursor") or {}).get("bottom")
        if not new_replies:
            return shown if isinstance(shown, int) and shown > returned else None
        if not next_cursor or next_cursor == cursor:
            return None
        cursor = next_cursor


def timeline(client, handle, limit=20):
    """Yield (post record, FxTwitter's status object) for up to `limit` of an account's newest
    posts, following FxTwitter's timeline cursor.

    A page holds about 20 posts whatever `count` asks for (probed 2026-11-21: 19 for count=100).
    A repost carries its original author, and `reposted_by` names the account asked for; the
    record gets that handle as `reposted_by`. Stops on a missing or repeated cursor or a page
    with no new posts.

    A 404 that outlasts the retries is an HttpError (`upstream_error`), never NotFound: the same
    body comes back for an unknown handle and for an existing account, and on 2026-11-21 about
    two in three requests for existing accounts got it (20 of 30; 2 of 6 accounts failed all
    three tries). `/2/profile/{handle}` did the same, so nothing here can confirm an account.
    """
    seen, cursor = set(), None
    while True:
        params = {"count": min(limit, TIMELINE_PAGE_MAX)} | ({"cursor": cursor} if cursor else {})
        url = f"{FX_API}/profile/{quote(handle, safe='')}/statuses?{urlencode(params)}"
        data, failure = fx_json(client, url, "results")
        if not data:
            if failure.status == 404 and not seen:
                raise HttpError(f"fxtwitter timeline {handle}: HTTP 404, which FxTwitter sends for an unknown "
                                "account and, often, for a real one. Check the spelling, rerun once after a "
                                f"minute, then use `rsrc x search 'from:{handle}'`")
            raise failure.error(f"fxtwitter timeline {handle}")
        added = 0
        for status in data["results"] if isinstance(data["results"], list) else []:
            if not isinstance(status, dict) or status.get("id") in seen:
                continue
            seen.add(status.get("id"))
            added += 1
            reposter = status.get("reposted_by")
            reposter = reposter.get("screen_name") if isinstance(reposter, dict) else None
            record = status_record(status)
            owner = reposter if status.get("reposted_by") is not None else record["author"]
            if not isinstance(owner, str) or owner.casefold() != handle.casefold():
                raise Mismatch(f"FxTwitter returned a post not attributed to @{handle}'s timeline")
            if reposter:
                record["reposted_by"] = reposter
            yield record, status
            if len(seen) >= limit:
                return
        next_cursor = (data.get("cursor") or {}).get("bottom")
        if not next_cursor or next_cursor == cursor or added == 0:
            return
        cursor = next_cursor


class Searcher:
    """FxTwitter `GET /2/search`, with the same `page()` contract as `search.Searcher`.

    The query (operators included) goes to X through FxTwitter's own accounts, so no cookies.
    """

    page_size = SEARCH_PAGE_MAX

    def __init__(self, client):
        self.client = client

    def page(self, query, product="Latest", cursor=None, count=SEARCH_PAGE_MAX):
        """One results page → (records, next_cursor).

        429 raises RateLimited. 404 is retried like a 5xx: no results is a 200 with `results: []`
        (probed 2026-11-11), so a lasting 404 is an outage, not an empty search. Any other 4xx
        (rejected query, 401/403) fails at once.
        """
        params = {"q": query, "feed": FEEDS[product], "count": count} | ({"cursor": cursor} if cursor else {})
        url = f"{FX_API}/search?{urlencode(params)}"
        for _ in self.client.tries(range(FX_TRIES)):
            data, failure = get_json(self.client, url)
            if data and isinstance(data.get("results"), list):
                records = [status_record(s) for s in data["results"] if isinstance(s, dict)]
                return records, (data.get("cursor") or {}).get("bottom")
            failure = failure or Failure("response has no results")
            # FxTwitter is sent no cookies, so its 401/403 is upstream_error, never auth_failed.
            if failure.status is not None and 400 <= failure.status < 500 and failure.status != 404:
                break
        raise failure.error("fxtwitter search")


def fx_json(client, url, key, *, stop_on_missing=False) -> tuple[dict | None, Failure | None]:
    """FxTwitter GET with up to FX_TRIES attempts until the response has `key`. A 401 (a protected
    account) is final."""
    for _ in client.tries(range(FX_TRIES)):
        data, failure = get_json(client, url, read_tombstone=stop_on_missing)
        if data and (data.get(key) is not None or (stop_on_missing and is_tombstone(data.get("status")))):
            return data, None
        failure = failure or Failure(f"response has no {key}")
        if failure.status == 401 or (stop_on_missing and failure.status in UNAVAILABLE):
            break
    return None, failure


def get_json(client, url, *, read_tombstone=False) -> tuple[dict | None, Failure | None]:
    """(data, None) on HTTP 200 with a JSON object, else (None, Failure). Raises RateLimited on 429."""
    try:
        status, body = client.request("GET", url, HEADERS)
    except DecodeError as e:
        return None, Failure(str(e))
    except NetworkError as e:
        return None, Failure(str(e), network=True)
    if status == 429:
        check_status(status, body)
    if status != 200:
        if read_tombstone and status in (403, 404):
            try:
                data = json.loads(body)
            except ValueError:
                data = None
            item = data.get("status") if isinstance(data, dict) else None
            if is_tombstone(item):
                return data, None
        return None, Failure(f"HTTP {status}", status=status)
    try:
        data = json.loads(body)
    except ValueError:
        return None, Failure("non-JSON response")
    return (data, None) if isinstance(data, dict) else (None, Failure("unexpected response"))


def _fx_poll(poll) -> dict | None:
    if not isinstance(poll, dict):
        return None
    fields = {k: poll[k] for k in ("ends_at", "time_left_en") if isinstance(poll.get(k), str)}
    if type(total := poll.get("total_votes")) is int and total >= 0:
        fields["total_votes"] = total
    choices = []
    for source in poll["choices"] if isinstance(poll.get("choices"), list) else []:
        row = source if isinstance(source, dict) else {}
        choice = {"label": row["label"] if isinstance(row.get("label"), str) else None}
        if type(count := row.get("count")) is int and count >= 0:
            choice["count"] = count
        if type(pct := row.get("percentage")) in (int, float) and 0 <= pct <= 100:
            choice["percentage"] = pct
        choices.append(choice)
    return {**fields, "choices": choices}


def status_record(status: dict) -> dict:
    author = (status.get("author") or {}).get("screen_name")
    quote = status.get("quote") if isinstance(status.get("quote"), dict) else None
    timestamp = status.get("created_timestamp")
    return make_record(
        id=status.get("id"),
        url=status.get("url"),
        author=author,
        created_at=_iso_from_timestamp(timestamp) if timestamp else None,
        text=status.get("text") if isinstance(status.get("text"), str) else None,
        likes=to_int(status.get("likes")),
        reposts=to_int(status.get("reposts")),
        replies=to_int(status.get("replies")),
        quotes=to_int(status.get("quotes")),
        views=to_int(status.get("views")),
        lang=status.get("lang"),
        reply_to_id=(status.get("replying_to") or {}).get("status"),
        quoted={"id": quote.get("id"), "author": (quote.get("author") or {}).get("screen_name"),
                "text": quote.get("text"), "media": fx_media(quote), "text_truncated": False,
                **({"poll": p} if (p := _fx_poll(quote.get("poll"))) is not None else {})} if quote else None,
        poll=_fx_poll(status.get("poll")),
        media=fx_media(status),
        article=fx_article(status.get("article")),
        text_truncated=False,
        source="fxtwitter",
    )


def fx_article(article) -> dict | None:
    """An X Article as Markdown: headings, lists, quotes and fenced code by block type; links, bold,
    italic and strikethrough in place; images as `![caption or image](URL)`; embedded posts as
    `[post: URL]`. An embed the article names but FxTwitter does not resolve stays as a marker such
    as `[image]`. Offsets in the article's ranges count code points (checked on emoji and CJK
    articles, Nov 2026)."""
    if not isinstance(article, dict):
        return None
    article_id, title, content = article.get("id"), article.get("title"), article.get("content")
    if not isinstance(article_id, str) or not isinstance(title, str) or not isinstance(content, dict):
        return None
    blocks, entities = content.get("blocks"), content.get("entityMap", {})
    if not isinstance(blocks, list):
        return None
    if isinstance(entities, list):
        entries = ((entry.get("key"), entry.get("value")) for entry in entities if isinstance(entry, dict))
    elif isinstance(entities, dict):
        entries = entities.items()
    else:
        entries = ()
    files = _article_files(article.get("media_entities"))

    # A malformed entity or block is skipped; it never costs the rest of the article.
    links, hrefs, embeds, shown_files = [], {}, {}, {}
    for key, value in entries:
        if not isinstance(key, (str, int)) or not isinstance(value, dict) or not isinstance(value.get("data"), dict):
            continue
        kind, data = value.get("type"), value["data"]
        if kind == "LINK" and isinstance(data.get("url"), str) and data["url"]:
            links.append(data["url"])
            hrefs[str(key)] = data["url"]
        elif kind == "TWEET":
            post = re.fullmatch(r"[0-9]+", str(data.get("tweetId")))
            embeds[str(key)] = f"[post: https://x.com/i/status/{post[0]}]" if post else "[post]"
        elif kind == "MARKDOWN" and isinstance(data.get("markdown"), str):
            embeds[str(key)] = data["markdown"].strip("\n")
        elif kind == "MEDIA":
            embeds[str(key)], shown_files[str(key)] = _article_media(data, files)
        elif kind == "DIVIDER":
            embeds[str(key)] = "---"
        elif isinstance(kind, str) and kind not in ("LINK", "TWEMOJI"):  # a TWEMOJI's character is in the text
            embeds[str(key)] = f"[{kind.lower()}]"

    cover = _article_file(article.get("cover_media"))
    parts = [("cover", 0, f"![cover image]({destination(cover)})")] if cover else []
    images = [cover] if cover else []
    numbers: dict[int, int] = {}
    for block in blocks:
        if not isinstance(block, dict) or not isinstance(block.get("type"), str):
            continue
        kind, text = block["type"], block.get("text")
        if kind != "atomic" and not isinstance(text, str):
            continue
        depth = min(block["depth"], MAX_DEPTH) if type(block.get("depth")) is int and block["depth"] > 0 else 0
        # A list keeps the counters of the lists it sits in; anything else ends every list.
        numbers = {d: n for d, n in numbers.items() if d < depth or (d == depth and kind == "ordered-list-item")} \
            if kind.endswith("list-item") else {}
        if kind == "atomic":
            text = _article_embed(block.get("entityRanges"), embeds)
            for entry in block.get("entityRanges") if isinstance(block.get("entityRanges"), list) else ():
                images += shown_files.get(str(entry.get("key")) if isinstance(entry, dict) else None, [])
        elif kind != "code-block":
            text = _inline(text, block, hrefs)
        if kind != "code-block" and not text.strip():
            if parts and parts[-1][0] == "code-block":  # an empty paragraph still ends a code sample
                parts.append(("break", 0, ""))
            continue
        if kind == "ordered-list-item":
            numbers[depth] = numbers.get(depth, 0) + 1
            text = f"{numbers[depth]}. {text}"
        elif kind != "code-block":
            text = ARTICLE_BLOCK_PREFIX.get(kind, "") + text
        if kind.endswith("list-item"):
            text = "    " * depth + text
        parts.append((kind, depth, text))
    if not any(text.strip() for kind, _, text in parts if kind != "cover"):
        return None
    return {"id": article_id, "title": title, "text": _join_blocks(parts), "links": list(dict.fromkeys(links)),
            "images": list(dict.fromkeys(images))}


MAX_DEPTH = 8  # list nesting kept; deeper items indent no further


def _join_blocks(parts: list[tuple[str, int, str]]) -> str:
    """Blocks separated by a blank line; items of one list, nested items included, by a line break;
    a run of code blocks inside one fence longer than any backtick run in it."""
    out, previous, code = [], (None, 0), []
    for kind, depth, text in [*parts, (None, 0, "")]:
        if kind == "code-block":
            code.append(text)
            previous = (kind, depth)
            continue
        if code:
            if any(line.strip() for line in code):
                out.append(fence("\n".join(code)))
            code = []
        if kind is None:
            break
        if kind == "break":
            previous = (kind, depth)
            continue
        in_list = kind.endswith("list-item") and previous[0] and previous[0].endswith("list-item")
        if in_list and (kind == previous[0] or depth or previous[1]):
            out[-1] += "\n" + text
        else:
            out.append(text)
        previous = (kind, depth)
    return "\n\n".join(out)


STYLE_MARKS = {"Bold": "**", "Italic": "*", "Strikethrough": "~~"}


def _inline(text: str, block: dict, hrefs: dict[str, str]) -> str:
    """A block's text with its links as `[text](URL)` and its bold, italic and strikethrough ranges marked."""
    styles: list[set[str]] = [set() for _ in text]
    targets: list[str | None] = [None] * len(text)
    for entry in block.get("inlineStyleRanges") if isinstance(block.get("inlineStyleRanges"), list) else ():
        if isinstance(entry, dict) and isinstance(entry.get("style"), str) and entry["style"] in STYLE_MARKS:
            for i in _span(entry, len(text)):
                styles[i].add(STYLE_MARKS[entry["style"]])
    for entry in block.get("entityRanges") if isinstance(block.get("entityRanges"), list) else ():
        if isinstance(entry, dict) and (href := hrefs.get(str(entry.get("key")))):
            for i in _span(entry, len(text)):
                targets[i] = href
    starts = [i for i in range(len(text)) if i == 0 or (styles[i], targets[i]) != (styles[i - 1], targets[i - 1])]
    out = []
    for start, end in zip(starts, [*starts[1:], len(text)]):
        segment, style, target = text[start:end], styles[start], targets[start]
        lead = segment[:len(segment) - len(segment.lstrip())]
        trail = segment[len(segment.rstrip()):]
        core = segment.strip()
        if core:
            if target and core != target:
                core = link(core, target)
            marks = "".join(mark for mark in STYLE_MARKS.values() if mark in style)
            core = marks + core + marks[::-1]
        out.append(lead + core + trail if core else segment)
    return "".join(out)


def _span(entry: dict, size: int) -> range:
    offset, length = entry.get("offset"), entry.get("length")
    if type(offset) is not int or type(length) is not int or offset < 0 or length < 1:
        return range(0)
    return range(min(offset, size), min(offset + length, size))


def _article_embed(ranges, embeds: dict[str, str]) -> str:
    """What an atomic block shows: its embedded post marker, Markdown, image, divider or embed marker."""
    if isinstance(ranges, list):
        shown = [embeds[str(entry.get("key"))] for entry in ranges
                 if isinstance(entry, dict) and embeds.get(str(entry.get("key")))]
        return "\n\n".join(shown)
    return ""


def _article_files(media) -> dict[str, str]:
    """Each article media ID mapped to its image file, from FxTwitter's `media_entities`."""
    files = {}
    for entry in media if isinstance(media, list) else ():
        media_id = entry.get("media_id") if isinstance(entry, dict) else None
        if isinstance(media_id, str) and media_id and (url := _article_file(entry)):
            files[media_id] = url
    return files


def _article_file(entry) -> str | None:
    info = entry.get("media_info") if isinstance(entry, dict) else None
    url = info.get("original_img_url") if isinstance(info, dict) else None
    return url if isinstance(url, str) and url.startswith("https://") else None


def _article_media(data: dict, files: dict[str, str]) -> tuple[str, list[str]]:
    """An article MEDIA embed as one `![caption](URL)` per image (`[image: caption]` when no file is
    listed for it), and the files shown."""
    caption = " ".join(data["caption"].split()) if isinstance(data.get("caption"), str) else ""
    shown, urls = [], []
    items = data.get("mediaItems")
    for item in items if isinstance(items, list) and items else [None]:
        media_id = item.get("mediaId") if isinstance(item, dict) else None
        url = files.get(media_id) if isinstance(media_id, str) else None
        if url:
            urls.append(url)
            shown.append(f"![{label(caption) or 'image'}]({destination(url)})")
        else:
            shown.append(f"[image: {caption}]" if caption else "[image]")
    return "\n\n".join(shown), urls


def fx_media(status: dict) -> list[dict]:
    """The post's photos, videos and GIFs from FxTwitter's `media.all`, in its order. An entry of
    another type, or without an http(s) address, is left out."""
    media = status.get("media") if isinstance(status.get("media"), dict) else {}
    entries = media.get("all") if isinstance(media.get("all"), list) else []
    records = [media_entry(e.get("type"), e.get("url"), e.get("duration")) for e in entries if isinstance(e, dict)]
    return [r for r in records if r]


def _syndication_poll(data: dict) -> dict | None:
    card = data.get("card")
    if not isinstance(card, dict) or not isinstance(card.get("name"), str):
        return None
    match = re.fullmatch(r"poll([2-4])choice(?:_\w+)?", card["name"])
    if not match:
        return None
    bindings = card.get("binding_values")
    def field(key, kind="string_value"):
        entry = bindings.get(key) if isinstance(bindings, dict) else None
        return entry.get(kind) if isinstance(entry, dict) else None

    choices = []
    for n in range(1, int(match[1]) + 1):
        label, count = field(f"choice{n}_label"), field(f"choice{n}_count")
        choice = {"label": label if isinstance(label, str) else None}
        if isinstance(count, str) and re.fullmatch(r"[0-9]{1,20}", count):
            choice["count"] = int(count)
        choices.append(choice)
    poll = {"choices": choices}
    if isinstance(ends := field("end_datetime_utc"), str):
        poll["ends_at"] = ends
    if field("counts_are_final", "boolean_value") is True:
        poll["time_left_en"] = "Final results"
    return poll


def syndication_record(data: dict) -> dict:
    """Counts other than likes aren't provided. For a long post (one with a `note_tweet`) syndication
    sends only the first part of the text, so the record says `text_truncated`."""
    quoted = data.get("quoted_tweet") if isinstance(data.get("quoted_tweet"), dict) else None
    created = data.get("created_at")
    return make_record(
        id=data["id_str"],
        author=(data.get("user") or {}).get("screen_name"),
        created_at=created[:19] + "Z" if created else None,
        text=_syndication_text(data),
        likes=to_int(data.get("favorite_count")),
        lang=data.get("lang"),
        reply_to_id=data.get("in_reply_to_status_id_str"),
        quoted={"id": quoted.get("id_str"), "author": (quoted.get("user") or {}).get("screen_name"),
                "text": _syndication_text(quoted), "media": legacy_media(quoted.get("mediaDetails")),
                "text_truncated": bool(quoted.get("note_tweet")),
                **({"poll": poll} if (poll := _syndication_poll(quoted)) is not None else {})} if quoted else None,
        poll=_syndication_poll(data),
        media=legacy_media(data.get("mediaDetails")),
        text_truncated=bool(data.get("note_tweet")),
        source="syndication",
    )


def _syndication_text(data: dict) -> str | None:
    """The post text with its t.co links replaced by the addresses X lists for them, and X's
    escaped `&`, `<` and `>` restored, as on the x-graphql route."""
    text = data.get("text")
    if not isinstance(text, str):
        return None
    text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    entities = data.get("entities") if isinstance(data.get("entities"), dict) else {}
    urls, media = ([e for e in entities.get(key) if isinstance(e, dict) and isinstance(e.get("url"), str)]
                   if isinstance(entities.get(key), list) else [] for key in ("urls", "media"))
    return expand_links(text, urls, media, data.get("id_str"))


def joined_iso(joined) -> str | None:
    """FxTwitter's `Tue Jan 29 07:56:05 +0000 2008` as `2008-01-29T07:56:05Z`; None if unreadable."""
    try:
        moment = datetime.strptime(joined, "%a %b %d %H:%M:%S %z %Y")
    except (TypeError, ValueError):
        return None
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_from_timestamp(timestamp) -> str:
    return datetime.fromtimestamp(int(timestamp), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
