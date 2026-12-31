"""RedNote (Xiaohongshu) notes and comments from the signed-in page's own answers."""

import re
from datetime import date, datetime, timezone
from decimal import Decimal
from urllib.parse import parse_qs, urlencode, urlsplit

from rsrc import envelope as env
from rsrc.channels import ego_page

CHANNEL = "rednote"
PACE_MS = 2000
SEARCH_PAGES = 2
COMMENT_PAGES = 6
HOSTS = {"rednote.com", "www.rednote.com", "xiaohongshu.com", "www.xiaohongshu.com"}
ID = re.compile(r"[a-fA-F0-9]{24}")
PATH = re.compile(rf"/(?:explore|search_result|discovery/item)/({ID.pattern})/?")
SORTS = {
    "general": ("综合", None),
    "latest": ("最新", "time_descending"),
    "likes": ("最多点赞", None),
    "comments": ("最多评论", None),
    "saves": ("最多收藏", None),
}
SUFFIXES = {"": 1, "千": 1000, "k": 1000, "万": 10000, "w": 10000}
# API code meanings from public reports, not observed in the December 2026 trial.
AUTH_CODES = (-100, -101, -104)
BLOCK_CODES = (300011, 300012, 300013, 300015)
MISSING_CODES = (-510000, -510001)
REFUSALS = (403, 429, 461, 471)
RULES = (
    ("blocked", "blocked", "RedNote refused the request ({detail}); stop RedNote for this session"),
    ("guest", "auth_failed", "sign in to RedNote in Ego Lite, then rerun"),
    ("missing", "not_found", "RedNote did not find the note or it is private"),
    ("down", "upstream_error", "RedNote could not answer the {kind} request (HTTP {status})"),
    ("unknown", "upstream_error", "RedNote returned an unreadable {kind} answer ({detail}); the page may have changed"),
)


def register(subparsers):
    parser = subparsers.add_parser(CHANNEL, help="RedNote (Xiaohongshu) notes through your login in Ego Lite")
    actions = parser.add_subparsers(dest="action", metavar="ACTION", required=True)
    search = actions.add_parser("search", help="search notes")
    search.add_argument("query", metavar="QUERY")
    search.add_argument("--sort", choices=SORTS, default="general", help="default: general")
    search.add_argument("--limit", type=int, default=20, help="notes, 1-40 (default 20)")
    search.add_argument("--since", type=date.fromisoformat, metavar="YYYY-MM-DD", help="drop older notes (UTC)")
    search.set_defaults(run=run_search)
    read = actions.add_parser("read", help="one note and its top-level comments with inline replies")
    read.add_argument("url", metavar="URL", help="note URL from rsrc rednote search, including xsec_token")
    read.add_argument("--comments", type=int, default=20, help="top-level comments, 0-50 (default 20)")
    read.set_defaults(run=run_read)


def run_search(args, ctx):
    if not args.query.strip() or not 1 <= args.limit <= 40:
        return env.usage(CHANNEL, "search", "provide a nonempty QUERY and --limit between 1 and 40")
    label, tag = SORTS[args.sort]
    inputs = dict(query=args.query, limit=args.limit, sort=args.sort, since=args.since.isoformat() if args.since else None)
    return _run(ctx, inputs, dict(action="search", query=args.query, limit=args.limit, sort=args.sort,
                                  label=label, tag=tag, search_pages=SEARCH_PAGES, since=args.since and int(datetime(
                                      args.since.year, args.since.month, args.since.day, tzinfo=timezone.utc).timestamp())))


def run_read(args, ctx):
    if not 0 <= args.comments <= 50:
        return env.usage(CHANNEL, "read", "--comments must be between 0 and 50")
    try:
        parts = urlsplit(args.url.strip())
    except ValueError:
        parts = urlsplit("")
    match = PATH.fullmatch(parts.path)
    tokens = parse_qs(parts.query, keep_blank_values=True).get("xsec_token", [])
    if (parts.scheme not in ("http", "https") or parts.netloc.lower() not in HOSTS or not match
            or len(tokens) != 1 or not tokens[0].strip()):
        return env.usage(CHANNEL, "read", "pass the full URL returned by rsrc rednote search, including xsec_token")
    return _run(ctx, dict(id=match[1], comments=args.comments),
                dict(action="read", id=match[1], token=tokens[0], comments=args.comments, comment_pages=COMMENT_PAGES))


class _Failure(Exception):
    pass


def _object(value):
    return value if isinstance(value, dict) else {}


def _answer(kind, answer, page=None):
    page = page or {}
    answer = _object(answer)
    body = _object(answer.get("body"))
    data = _object(body.get("data"))
    code, status = body.get("code"), answer.get("status")
    url = urlsplit(page.get("url", ""))
    challenge = any(p in url.path for p in ("/website-login/error", "/website-login/captcha"))
    detail = f"HTTP {status}, code {code}, {body.get('msg', '')}"
    if challenge:
        detail = "error_code " + parse_qs(url.query).get("error_code", ["unknown"])[0]
    facts = {
        "blocked": challenge or page.get("blocked") or page.get("status") in REFUSALS
                   or status in REFUSALS or code in BLOCK_CODES,
        "guest": page.get("signed_in") is False or data.get("guest") is True or code in AUTH_CODES,
        "missing": kind == "feed" and (code in MISSING_CODES or (code == 0 and data.get("items") == [])),
        "down": type(status) is int and status >= 500,
        "unknown": ((page and page.get("signed_in") is not True) or status != 200 or type(code) is not int or code != 0
                    or body.get("success") is False),
    }
    for fact, error, message in RULES:
        if facts[fact]:
            raise _Failure(error, message.format(kind=kind, detail=detail, status=status))
    return data


def _load(ctx, request):
    inputs = {**request, "refusals": REFUSALS, "stop_codes": AUTH_CODES + BLOCK_CODES, "hosts": sorted(HOSTS)}
    page, failure, attempt = ego_page.load(ctx, inputs, "RedNote", PACE_MS)
    if not failure:
        failures = []
        login = {"kind": "login", "status": page.get("status"), "body": {"code": 0}}
        for answer in [*page.get("failures", []), login]:
            try:
                _answer(answer["kind"], answer, page)
            except _Failure as exc:
                failures.append(exc.args)
        if page.get("url"):
            final = urlsplit(page["url"])
            if final.scheme != "https" or final.netloc not in HOSTS:
                failures.append(("upstream_error", "RedNote redirected outside the expected site"))
        if failures:
            priority = [code for _, code, _ in RULES]
            failure = min(failures, key=lambda f: priority.index(f[0]))
            attempt["outcome"] = failure[0]
    return page, failure, attempt


def probe(ctx):
    _, failure, attempt = _load(ctx, {"action": "check"})
    return attempt, failure


def _run(ctx, inputs, request):
    page, failure, attempt = _load(ctx, request)
    meta = {"attempts": [attempt], "notes": []}
    items = []
    if page and page.get("signed_in") is True:
        try:
            url = urlsplit(page.get("origin") or page.get("url", ""))
            if url.scheme != "https" or url.netloc not in HOSTS:
                raise _Failure("upstream_error", "RedNote redirected outside the expected site")
            origin = f"https://{url.netloc}"
            if request["action"] == "search":
                _search(page, origin, inputs, items, meta)
            else:
                _read(page, origin, request, items, meta)
        except _Failure as exc:
            failure = failure or exc.args
            attempt["outcome"] = failure[0]
    return env.envelope(CHANNEL, request["action"], inputs, ego_page.BACKEND, items, meta=meta,
                        error=env.error(*failure) if failure else None)


def _changed(what):
    raise _Failure("upstream_error", f"RedNote sent no readable {what}; the page may have changed")


def _optional_list(obj, key):
    value = obj.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        _changed(key)
    return value


def _rows(kind, answer):
    data = _answer(kind, answer)
    rows = data.get("comments" if kind == "comments" else "items")
    if not isinstance(rows, list):
        _changed(kind)
    if kind != "feed" and not isinstance(data.get("has_more"), bool):
        _changed(kind)
    return rows, data.get("has_more")


def _search(page, origin, inputs, items, meta):
    if not page.get("search"):
        _changed("search results")
    seen, old = set(), 0
    for answer in page["search"]:
        rows, more = _rows("search", answer)
        for row in rows:
            if len(items) == inputs["limit"]:
                break
            row = _object(row)
            if row.get("model_type") in ("hot_query", "rec_query"):
                continue
            item = _note(origin, row, row.get("xsec_token"), search=True)
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            if inputs["since"] and item["published_at"][:10] < inputs["since"]:
                old += 1
            else:
                item["raw"]["sort_tag"] = answer.get("tag")
                items.append(item)
        if len(items) == inputs["limit"]:
            break
    if more and len(page["search"]) >= SEARCH_PAGES and len(items) < inputs["limit"]:
        meta["truncated"] = "request_cap"
    if page.get("interrupted"):
        raise _Failure("network_error", "The RedNote page failed before the second page of results loaded")
    if page.get("stalled"):
        _changed("second search page")
    if old:
        meta["notes"].append(f"{old} note(s) published before --since dropped")


def _read(page, origin, request, items, meta):
    rows, _ = _rows("feed", page.get("feed"))
    note = _note(origin, _object(rows[0]), request["token"], search=False)
    if note["id"] != request["id"]:
        raise _Failure("url_mismatch", f"asked for {request['id']}, RedNote returned {note['id']}")
    items.append(note)
    limit = request["comments"]
    if not limit:
        return
    answers = page.get("comments") or []
    seen, more = set(), True
    for answer in answers:
        rows, more = _rows("comments", answer)
        for row in rows:
            comment = _comment(_object(row), note)
            if comment["id"] not in seen:
                items.append(comment)
                seen.add(comment["id"])
                if len(seen) == limit:
                    return
    if len(seen) < limit:
        if more and len(answers) < COMMENT_PAGES:
            _changed("next comment page")
        if more:
            meta["truncated"] = "request_cap"
        why = "request cap reached" if more else "no more top-level comments"
        meta["notes"].append(f"{len(seen)} of --comments {limit}: {why}")


def _text(value):
    return value if isinstance(value, str) and value else None


def _utc(ms):
    if type(ms) is int and 0 <= ms < 253402300800000:
        return datetime.fromtimestamp(ms // 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def _count(value, raw, key):
    if type(value) is int and value >= 0:
        return value
    if not isinstance(value, str):
        return None
    if not value.isdecimal():
        raw.setdefault("counts", {})[key] = value
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([千k万w]?)\+?", value.strip().lower())
    if not match:
        return None
    number = Decimal(match[1]) * SUFFIXES[match[2]]
    return int(number) if number == int(number) else None


def _note(origin, row, token, *, search):
    card = _object(row.get("note_card"))
    note_id = row.get("id") if search else card.get("note_id")
    if not ID.fullmatch(_text(note_id) or "") or not (_text(token) or "").strip() or not _text(card.get("type")):
        _changed("note")
    query = urlencode({"xsec_token": token, "xsec_source": "pc_search"})
    user = _object(card.get("user"))
    raw = dict(kind="note", type=card["type"], user_id=user.get("user_id"))
    if search:
        published = _utc(int(note_id[:8], 16) * 1000)
        raw["corner_tag_info"] = card.get("corner_tag_info")
    else:
        published = _utc(card.get("time"))
        translation = _object(card.get("note_translation"))
        raw.update(ip_location=card.get("ip_location"), updated_at=_utc(card.get("last_update_time")),
                   tags=card.get("tag_list"), media=[x["url_default"] for x in _optional_list(card, "image_list")
                                                    if _text(_object(x).get("url_default"))],
                   translation={k: translation[k] for k in ("title_trans", "desc_trans", "desc_language") if k in translation})
    counts = _object(card.get("interact_info"))
    fields = {"likes": "liked_count", "saves": "collected_count", "comments": "comment_count",
              "shares": "shared_count" if search else "share_count"}
    return env.item(id=note_id, url=f"{origin}/explore/{note_id}?{query}", source=CHANNEL, published_at=published,
                    author=_text(user.get("nickname")), title=_text(card.get("display_title" if search else "title")),
                    text=None if search else _text(card.get("desc")), raw=raw,
                    engagement={key: _count(counts.get(field), raw, key) for key, field in fields.items()})


def _comment(row, note, *, reply=False):
    if not _text(row.get("id")) or row.get("note_id", note["id"]) != note["id"] or "content" not in row:
        _changed("comment")
    user = _object(row.get("user_info"))
    raw = dict(kind="reply" if reply else "comment", note_id=note["id"], user_id=user.get("user_id"),
               translation=_text(row.get("content_translation")), ip_location=row.get("ip_location"),
               is_author="is_author" in _optional_list(row, "show_tags"))
    if reply:
        raw["target_comment"] = _object(row.get("target_comment")).get("id")
    else:
        raw["reply_count"] = _count(row.get("sub_comment_count"), raw, "reply_count")
        raw["replies"] = [_comment(_object(r), note, reply=True) for r in _optional_list(row, "sub_comments")]
    return env.item(id=row["id"], url=note["url"], source=CHANNEL, published_at=_utc(row.get("create_time")),
                    author=_text(user.get("nickname")), text=_text(row.get("content")), raw=raw,
                    engagement={"likes": _count(row.get("like_count"), raw, "likes")})
