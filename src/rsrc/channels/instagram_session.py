"""Instagram answers from one signed-in Ego Lite page."""

import re
from datetime import datetime, timezone
from urllib.parse import urlencode

from rsrc import envelope as env
from rsrc.channels import ego_page

BASE = "https://www.instagram.com"
GRID = "xdt_fbsearch__top_serp_graphql"
GRID_UNIT = "XDTTopSerpMediaGridUnit"
UNRECOGNIZED = ("upstream_error", "Instagram answered in a shape rsrc does not recognize. The page may have changed.")
RULES = (
    ("rate_limited", "rate_limited", "Instagram rate-limited the session. Stop Instagram for this session."),
    ("blocked", "blocked", "Instagram showed a challenge or refused access. Stop Instagram for this session."),
    ("signed_out", "auth_failed", "Sign in to Instagram in Ego Lite before searching or reading comments."),
    ("unanswered", "network_error", "Instagram did not answer: the request failed."),
    ("down", "upstream_error", "Instagram answered with a server error."),
    ("unrecognized", *UNRECOGNIZED),
)
COMMENT_PAGES = 10  # the page script's limit
# Each saved answer is judged as the page was when it came: a later challenge does not undo it.
READY = {"signed_in": True}


def _load(ctx, action, **inputs):
    return ego_page.load(ctx, {"action": action, **inputs}, "Instagram", 1500, script_name="instagram_search_page.js")


def classify(page, answer=None):
    statuses = [page.get("status")]
    paths = [page.get("path", "").rstrip("/") + "/"]
    if answer is not None:
        statuses.append(answer.get("status"))
        paths.append(answer.get("path", "").rstrip("/") + "/")
    facts = {
        "rate_limited": 429 in statuses or page.get("rate_limited") or (answer and answer.get("rate_limited")),
        "blocked": 403 in statuses or page.get("blocked") or any(
            path.startswith(("/auth_platform/recaptcha/", "/challenge/")) for path in paths),
        "signed_out": 401 in statuses or page.get("signed_in") is False or any(
            path.startswith("/accounts/login/") for path in paths),
        "unanswered": answer is not None and answer.get("status") is None,
        "down": any(type(status) is int and status >= 500 for status in statuses),
        "unrecognized": page.get("signed_in") is not True or any(status not in (None, 200) for status in statuses),
    }
    if answer is not None:
        body = answer.get("body")
        if isinstance(body, dict):
            if body.get("message") == "login_required":
                facts["signed_out"] = True
            elif body.get("message") in ("challenge_required", "checkpoint_required"):
                facts["blocked"] = True
        if answer.get("status") != 200 or not isinstance(body, dict):
            facts["unrecognized"] = True
        elif isinstance(body.get("data"), dict) and GRID in body["data"]:
            viewer = body["data"].get("xdt_viewer") or {}
            if not (viewer.get("user") or {}).get("id"):
                facts["signed_out"] = True
    for fact, code, message in RULES:
        if facts[fact]:
            return code, message
    return None


def _utc(seconds):
    if type(seconds) is not int:
        raise ValueError
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _engagement(row):
    counts = {"comments": row.get("comment_count")}
    if not row.get("like_and_view_counts_disabled"):
        counts["likes"] = row.get("like_count")
        counts["views"] = row.get("view_count") if row.get("view_count") is not None else row.get("play_count")
    return {key: n for key, n in counts.items() if type(n) is int} or None


def _post(row):
    code, author = row["code"], row["user"]["username"]
    if not re.fullmatch(r"[\w-]+", code, re.ASCII) or not isinstance(author, str) or not author or not str(row["pk"]).isdigit():
        raise ValueError
    kind = "reel" if row["product_type"] == "clips" else "carousel" if row["media_type"] == 8 else "post"
    return env.item(id=code, url=f"{BASE}/{'reel' if kind == 'reel' else 'p'}/{code}/", author=author,
                    published_at=_utc(row["taken_at"]), text=(row.get("caption") or {}).get("text"),
                    source="instagram", engagement=_engagement(row), raw={"kind": kind, "pk": str(row["pk"])})


def _posts(body):
    grid = body["data"][GRID]
    more = grid["page_info"]["has_next_page"]
    if not isinstance(grid["edges"], list) or not isinstance(more, bool):
        raise ValueError
    posts = []
    for edge in grid["edges"]:
        kind = edge["node"]["__typename"]
        if not isinstance(kind, str):
            raise ValueError
        # Other units (the accounts that match the query, a header) sit beside the post grids.
        if kind != GRID_UNIT:
            continue
        rows = edge["node"]["items"]
        if not isinstance(rows, list) or not rows:
            raise ValueError
        posts.extend(_post(row) for row in rows)
    return posts, more


INVALID = (AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError, OSError)


def search(args, ctx):
    if not args.query.strip():
        return env.usage("instagram", "search", "QUERY must not be empty")
    if not 1 <= args.limit <= 48:
        return env.usage("instagram", "search", "--limit must be between 1 and 48")
    since = args.since.isoformat() if args.since else None
    inputs = {"query": args.query, "limit": args.limit, "since": since}
    url = f"{BASE}/explore/search/keyword/?{urlencode({'q': args.query})}"
    page, failure, attempt = _load(ctx, "search", url=url, limit=args.limit, since=since and int(
        datetime(args.since.year, args.since.month, args.since.day, tzinfo=timezone.utc).timestamp()))
    notes, posts, truncated = [], {}, None
    if not failure:
        answers = page.get("search")
        try:
            if not answers:
                failure = classify(page) or UNRECOGNIZED
            for answer in answers or []:
                failure = classify(READY, answer) and classify(page, answer)
                if failure:
                    break
                rows, more = _posts(answer["body"])
                for post in rows:
                    posts.setdefault(post["id"], post)
            failure = failure or classify(page)
        except INVALID:
            failure = classify(page) or UNRECOGNIZED
    items = [p for p in posts.values() if not since or p["published_at"] >= since]
    if dropped := len(posts) - len(items):
        notes.append(f"{dropped} post(s) published before --since dropped")
    if failure:
        attempt["outcome"] = failure[0]
    elif len(items) < args.limit:
        why = ("Instagram loaded no more results after a scroll" if page.get("stalled")
               else "Instagram has no more results" if not more
               else "stopped after 2 result pages" if len(answers) >= 2 else None)
        if since and more and len(answers) >= 2 and not page.get("stalled"):
            truncated = "request_cap"
        if why:
            notes.append(f"{len(items)} of --limit {args.limit}: {why}")
    return env.envelope("instagram", "search", inputs, ego_page.BACKEND, items[:args.limit],
                        meta={"attempts": [attempt], "notes": notes, "truncated": truncated}, error=env.error(*failure) if failure else None)


def probe(ctx):
    page, failure, attempt = _load(ctx, "check")
    failure = failure or classify(page)
    if failure:
        attempt["outcome"] = failure[0]
    return attempt, failure


def _media_pk(code):
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    pk = 0
    for char in code:
        pk = pk * 64 + alphabet.index(char)
    return str(pk)


def _comment(row, post, pk):
    if not str(row["pk"]).isdigit() or str(row.get("media_id", pk)) != pk:
        raise ValueError
    likes = row.get("comment_like_count")
    return env.item(id=str(row["pk"]), url=post["url"], author=row["user"]["username"],
                    published_at=_utc(row["created_at"]), text=row["text"], source="instagram",
                    engagement={"likes": likes} if type(likes) is int else None,
                    raw={"kind": "comment", "reply_count": row.get("child_comment_count")})


def _read_answers(page, post, pk, comments):
    info = page.get("info")
    failure = classify(page) if info is None else classify(READY, info) and classify(page, info)
    if failure:
        return failure
    if not info or info["body"].get("status") != "ok":
        return UNRECOGNIZED
    row = info["body"]["items"][0]
    if str(row["pk"]) != pk:
        return "url_mismatch", "Instagram returned details for another post."
    post.update(published_at=_utc(row["taken_at"]), engagement=_engagement(row))
    if row.get("comments_disabled") is True:
        return classify(page)
    if not page.get("comments"):
        return classify(page) or UNRECOGNIZED
    for answer in page["comments"]:
        failure = classify(READY, answer) and classify(page, answer)
        if failure:
            return failure
        body = answer["body"]
        if body.get("status") != "ok" or not isinstance(body.get("comments"), list):
            return UNRECOGNIZED
        for row in body["comments"]:
            comment = _comment(row, post, pk)
            comments.setdefault(comment["id"], comment)
    return classify(page)


def enrich(ctx, items, requested, attempts, notes):
    post = items[0]
    pk = _media_pk(post["id"])
    limit = 20 if requested is None else requested
    page, failure, attempt = _load(ctx, "read", pk=pk, comments=limit)
    attempts.append(attempt)
    comments = {}
    if not failure:
        try:
            failure = _read_answers(page, post, pk, comments)
        except INVALID:
            failure = classify(page) or UNRECOGNIZED
    items.extend(list(comments.values())[:limit])
    if failure:
        attempt["outcome"] = failure[0]
        if requested is None and failure[0] in ("auth_failed", "blocked"):
            signed_in = failure[0] == "blocked" and page.get("signed_in") is True
            notes.append((f"{min(len(comments), limit)} of --comments {limit}: " if signed_in
                          else "Comments need an Instagram login in Ego Lite. ") + failure[1])
            return None
        return env.error(*failure)
    if len(comments) < limit:
        why = (f"stopped after {COMMENT_PAGES} comment pages" if page.get("capped")
               else "Instagram returned fewer top-level comments")
        notes.append(f"{len(comments)} of --comments {limit}: {why}")
    return None
