"""Search X posts and read account timelines through the Xquik REST API (x-api-key, no X login).

API spec: https://xquik.com/openapi.json
"""

from contextlib import ExitStack
import json
import re
from urllib.parse import quote, urlencode

from rsrc.channels.x import fx, search
from rsrc.channels.x.record import LEGACY_TYPES, finite, make_record, media_entry, to_int
from rsrc.http import TIMEOUT_S, AuthError, Blocked, HttpError, NotFound, RateLimited

API = "https://xquik.com/api/v1"
HOST = "xquik.com"
SEARCH_PAGE_MAX = 100
TIMELINE_PAGE_MAX = 100
POLL_CARD_RE = re.compile(r"poll([2-4])choice(?:_\w+)?")
KNOWN_403 = {
    "protected_account": "protected account",
    "api_key_budget_reached": "API key spending cap reached",
    "api_key_paused": "API key is paused",
    "ip_not_allowed": "client IP is not allowed for this API key",
    "insufficient_scope": "API key lacks required read scope",
}


def headers(api_key: str) -> dict[str, str]:
    return {
        "accept": "application/json",
        "x-api-key": api_key,
        "X-Xquik-Page-Budget-Ms": str(TIMEOUT_S * 1000),
    }


class Searcher:
    """Xquik `GET /api/v1/x/tweets/search`, with the same `page()` contract as `search.Searcher`."""

    page_size = SEARCH_PAGE_MAX

    def __init__(self, client, api_key: str):
        self.client = client
        self.api_key = api_key
        self._stack = None

    def __enter__(self):
        self._stack = ExitStack()
        self._stack.enter_context(self.client.reuse_https(HOST))
        return self

    def __exit__(self, *exc):
        if self._stack is not None:
            self._stack.close()
            self._stack = None

    def page(self, query, product="Latest", cursor=None, count=SEARCH_PAGE_MAX):
        """One results page -> (records, next_cursor)."""
        params = {"q": query, "queryType": product, "limit": count} | ({"cursor": cursor} if cursor else {})
        data = _get_json(self.client, self.api_key, f"{API}/x/tweets/search?{urlencode(params)}", "xquik search")
        tweets = data.get("tweets")
        if not isinstance(tweets, list):
            raise HttpError("xquik search: response has no tweets list")
        records = [tweet_record(tweet) for tweet in tweets]
        return records, _next_cursor(data)


def timeline(client, api_key: str, handle: str, limit: int = 20) -> tuple[dict | None, list[dict], bool]:
    """Read an account's newest posts from `GET /api/v1/x/users/{handle}/tweets`.

    Returns (profile_record_or_None, post_records, capped).
    """
    account = None
    posts: dict[str, dict] = {}
    seen_entries: set[str] = set()
    cursor = None
    with client.reuse_https(HOST):
        while len(posts) < limit:
            if posts and client.spent:
                return account, list(posts.values()), True
            params = {"pageSize": min(limit - len(posts), TIMELINE_PAGE_MAX)} | ({"cursor": cursor} if cursor else {})
            url = f"{API}/x/users/{quote(handle, safe='')}/tweets?{urlencode(params)}"
            data = _get_json(client, api_key, url, f"xquik timeline {handle}", missing=True)
            tweets = data.get("tweets")
            if not isinstance(tweets, list):
                raise HttpError(f"xquik timeline {handle}: response has no tweets list")
            added = 0
            for entry in tweets:
                if not isinstance(entry, dict):
                    raise HttpError(f"xquik timeline {handle}: returned an unreadable post")
                entry_id = entry.get("id")
                if not isinstance(entry_id, str) or not fx.BARE_ID_RE.fullmatch(entry_id):
                    raise HttpError(f"xquik timeline {handle}: returned a post without a valid ID")
                if entry_id in seen_entries:
                    continue
                seen_entries.add(entry_id)
                author = entry.get("author")
                owner = _username(author)
                if not isinstance(owner, str) or owner.casefold() != handle.casefold():
                    raise fx.Mismatch(f"Xquik returned a post not attributed to @{handle}'s timeline")
                if account is None and isinstance(author, dict):
                    account = profile_record(author)
                repost = entry.get("retweeted_tweet")
                if isinstance(repost, dict):
                    record = tweet_record(repost)
                    record["reposted_by"] = owner
                else:
                    record = tweet_record(entry)
                if record["id"] not in posts:
                    posts[record["id"]] = record
                    added += 1
                    if len(posts) >= limit:
                        return account, list(posts.values()), False
            next_cursor = _next_cursor(data)
            if not next_cursor or next_cursor == cursor or added == 0:
                break
            cursor = next_cursor
    return account, list(posts.values()), False


def _get_json(client, api_key: str, url: str, context: str, *, missing: bool = False) -> dict:
    """GET JSON from Xquik, mapping statuses to rsrc error classes without echoing response bodies."""
    status, body = client.request("GET", url, headers(api_key))
    if 300 <= status < 400:
        raise Blocked(f"{context}: unexpected redirect (HTTP {status})")
    if status == 429:
        raise RateLimited("HTTP 429: rate limited; stop and retry later")
    if status == 401:
        raise AuthError(f"{context}: authentication failed (HTTP 401); check XQUIK_API_KEY")
    if status == 402:
        raise Blocked(f"{context}: credits required (HTTP 402); add credits at https://dashboard.xquik.com/en/billing")
    if status == 403:
        reason = _known_403_reason(body)
        detail = f": {reason} (HTTP 403)" if reason else ": access refused (HTTP 403)"
        raise Blocked(f"{context}{detail}")
    if status == 404:
        if missing:
            raise NotFound(f"{context}: account not found (HTTP 404)")
        raise HttpError(f"{context}: HTTP 404")
    if body.lstrip()[:1] == b"<":
        raise Blocked(f"{context}: returned a page instead of JSON (HTTP {status})")
    if status != 200:
        raise HttpError(f"{context}: HTTP {status}")
    try:
        data = json.loads(body)
    except ValueError:
        raise HttpError(f"{context}: non-JSON response") from None
    if not isinstance(data, dict):
        raise HttpError(f"{context}: unrecognized response")
    return data


def _known_403_reason(body: bytes) -> str | None:
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    for field in ("error", "reason"):
        value = data.get(field)
        if isinstance(value, str) and value in KNOWN_403:
            return KNOWN_403[value]
    return None


def _next_cursor(data: dict) -> str | None:
    if not data.get("has_next_page"):
        return None
    value = data.get("next_cursor")
    return value if isinstance(value, str) and value else None


def _username(author) -> str | None:
    if not isinstance(author, dict):
        return None
    for key in ("username", "userName", "screen_name"):
        value = author.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def tweet_record(tweet: dict) -> dict:
    if not isinstance(tweet, dict):
        raise HttpError("xquik returned an unreadable post")
    post_id = tweet.get("id")
    if not isinstance(post_id, str) or not fx.BARE_ID_RE.fullmatch(post_id):
        raise HttpError("xquik returned a post without a valid ID")
    author = _username(tweet.get("author"))
    quoted = tweet.get("quoted_tweet") if isinstance(tweet.get("quoted_tweet"), dict) else None
    url = None if author else (tweet.get("url") if isinstance(tweet.get("url"), str) else None)
    return make_record(
        id=post_id,
        url=url,
        author=author,
        created_at=fx.joined_iso(tweet.get("createdAt")),
        text=_tweet_text(tweet, post_id),
        likes=to_int(tweet.get("likeCount")),
        reposts=to_int(tweet.get("retweetCount")),
        replies=to_int(tweet.get("replyCount")),
        quotes=to_int(tweet.get("quoteCount")),
        views=to_int(tweet.get("viewCount")),
        lang=tweet.get("lang") if isinstance(tweet.get("lang"), str) else None,
        reply_to_id=tweet.get("inReplyToId") if isinstance(tweet.get("inReplyToId"), str) and tweet["inReplyToId"] else None,
        conversation_id=tweet.get("conversationId") if isinstance(tweet.get("conversationId"), str) and tweet["conversationId"] else None,
        quoted=_quoted_record(quoted) if quoted else None,
        poll=_xquik_poll(tweet.get("card")),
        media=_xquik_media(tweet.get("media")),
        text_truncated=False,
        source="xquik",
    )


def _quoted_record(quoted: dict) -> dict:
    quoted_id = quoted.get("id") if isinstance(quoted.get("id"), str) else None
    record = {
        "id": quoted_id,
        "author": _username(quoted.get("author")),
        "text": _tweet_text(quoted, quoted_id),
        "media": _xquik_media(quoted.get("media")),
        "text_truncated": False,
    }
    if (poll := _xquik_poll(quoted.get("card"))) is not None:
        record["poll"] = poll
    return record


def _tweet_text(tweet: dict, post_id: str | None) -> str | None:
    note = tweet.get("noteTweet") if isinstance(tweet.get("noteTweet"), dict) else None
    text = note.get("text") if note and isinstance(note.get("text"), str) and note["text"] else tweet.get("text")
    if not isinstance(text, str):
        return None
    text = text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
    urls = _entity_urls(tweet.get("entities")) + _entity_urls(note.get("entities") if note else None)
    media_links = []
    for entry in tweet.get("media") if isinstance(tweet.get("media"), list) else ():
        if isinstance(entry, dict) and isinstance(entry.get("url"), str):
            expanded = entry.get("expandedUrl") or entry.get("expanded_url")
            media_links.append({"url": entry["url"], "expanded_url": expanded})
    return search.expand_links(text, urls, media_links, post_id)


def _entity_urls(entities) -> list[dict]:
    if not isinstance(entities, dict) or not isinstance(entities.get("urls"), list):
        return []
    out = []
    for entry in entities["urls"]:
        if isinstance(entry, dict) and isinstance(entry.get("url"), str):
            expanded = entry.get("expanded_url") or entry.get("expandedUrl")
            out.append({"url": entry["url"], "expanded_url": expanded})
    return out


def _xquik_media(entries) -> list[dict]:
    media = []
    for entry in entries if isinstance(entries, list) else ():
        if not isinstance(entry, dict):
            continue
        raw_kind = entry.get("type")
        kind = LEGACY_TYPES.get(raw_kind) if isinstance(raw_kind, str) else None
        if not kind:
            continue
        url, duration = entry.get("mediaUrl"), None
        if kind != "photo":
            variants = entry.get("videoVariants") if isinstance(entry.get("videoVariants"), list) else []
            mp4s = [v for v in variants if isinstance(v, dict)
                    and (v.get("contentType") or v.get("content_type")) == "video/mp4"
                    and media_entry(kind, v.get("url"), None)]
            url = max(mp4s, key=lambda v: finite(v.get("bitrate")) or 0).get("url") if mp4s else None
            millis = finite(entry.get("durationMillis"))
            duration = millis / 1000 if millis is not None else None
        item = media_entry(kind, url, duration)
        if item:
            media.append(item)
    return media


def _xquik_poll(card) -> dict | None:
    if not isinstance(card, dict) or not isinstance(card.get("name"), str):
        return None
    match = POLL_CARD_RE.fullmatch(card["name"])
    if not match:
        return None
    bindings = card.get("bindingValues")
    if not isinstance(bindings, dict):
        return None

    def field(key: str, kind: str = "string_value"):
        value = bindings.get(key)
        if isinstance(value, dict):
            return value.get(kind)
        return value

    choices = []
    for n in range(1, int(match[1]) + 1):
        label, count = field(f"choice{n}_label"), field(f"choice{n}_count")
        choice = {"label": label if isinstance(label, str) else None}
        if isinstance(count, str) and re.fullmatch(r"[0-9]{1,20}", count):
            choice["count"] = int(count)
        elif type(count) is int and count >= 0:
            choice["count"] = count
        choices.append(choice)
    poll = {"choices": choices}
    if isinstance(ends := field("end_datetime_utc"), str):
        poll["ends_at"] = ends
    if field("counts_are_final", "boolean_value") is True:
        poll["time_left_en"] = "Final results"
    return poll


def profile_record(user: dict) -> dict:
    name = _username(user)
    website = user.get("url") if isinstance(user.get("url"), str) and user["url"] else None
    return {
        "id": user.get("id"),
        "screen_name": name,
        "url": f"https://x.com/{name}" if name else None,
        "type": "profile",
        "name": user.get("name"),
        "description": user.get("description"),
        "location": user.get("location"),
        "followers": to_int(user.get("followers")),
        "following": to_int(user.get("following")),
        "statuses": to_int(user.get("statusesCount")),
        "likes": to_int(user.get("favouritesCount")),
        "media_count": to_int(user.get("mediaCount")),
        "joined": user.get("createdAt"),
        "protected": user.get("protected"),
        "avatar_url": user.get("profilePicture"),
        "banner_url": user.get("profileBannerUrl") or user.get("coverPicture"),
        "website": {"url": website} if website else None,
    }
