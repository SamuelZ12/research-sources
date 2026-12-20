"""Instagram answers from one signed-in Ego Lite page."""

import re
from datetime import datetime, timezone
from urllib.parse import urlencode

from rsrc import envelope as env
from rsrc.channels import ego_page

BASE = "https://www.instagram.com"
GRID = "xdt_fbsearch__top_serp_graphql"
UNRECOGNIZED = ("upstream_error", "Instagram answered in a shape rsrc does not recognize. The page may have changed.")
RULES = (
    ("rate_limited", "rate_limited", "Instagram rate-limited the session. Stop Instagram for this session."),
    ("blocked", "blocked", "Instagram showed a challenge or refused access. Stop Instagram for this session."),
    ("signed_out", "auth_failed", "Sign in to Instagram in Ego Lite before searching or reading comments."),
    ("unrecognized", *UNRECOGNIZED),
)


def _load(ctx, action, **inputs):
    return ego_page.load(ctx, {"action": action, **inputs}, "Instagram", 1500, script_name="instagram_search_page.js")


def classify(page, answer=None):
    statuses = [page.get("status")]
    paths = [page.get("path", "")]
    if answer is not None:
        statuses.append(answer.get("status"))
        paths.append(answer.get("path", ""))
    facts = {
        "rate_limited": 429 in statuses,
        "blocked": 403 in statuses or page.get("blocked") or any(
            path.startswith(("/auth_platform/recaptcha/", "/challenge/")) for path in paths),
        "signed_out": 401 in statuses or page.get("signed_in") is False or any(
            path.startswith("/accounts/login/") for path in paths),
        "unrecognized": page.get("signed_in") is not True or any(status not in (None, 200) for status in statuses),
    }
    if answer is not None:
        body = answer.get("body")
        if isinstance(body, dict) and body.get("message") == "login_required":
            facts["signed_out"] = True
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
    page, failure, attempt = _load(ctx, "search", url=url, limit=args.limit)
    notes, posts = [], {}
    if not failure:
        answers = page.get("search")
        try:
            if not answers:
                failure = classify(page) or UNRECOGNIZED
            for answer in answers or []:
                failure = classify(page, answer)
                if failure:
                    break
                rows, more = _posts(answer["body"])
                for post in rows:
                    posts.setdefault(post["id"], post)
        except INVALID:
            failure = UNRECOGNIZED
    items = [p for p in posts.values() if not since or p["published_at"] >= since]
    if dropped := len(posts) - len(items):
        notes.append(f"{dropped} post(s) published before --since dropped")
    if failure:
        attempt["outcome"] = failure[0]
    elif len(items) < args.limit:
        why = ("Instagram loaded no more results after a scroll" if page.get("stalled")
               else "Instagram has no more results" if not more
               else "stopped after 2 result pages" if len(answers) >= 2 else None)
        if why:
            notes.append(f"{len(items)} of --limit {args.limit}: {why}")
    return env.envelope("instagram", "search", inputs, ego_page.BACKEND, items[:args.limit],
                        meta={"attempts": [attempt], "notes": notes}, error=env.error(*failure) if failure else None)
