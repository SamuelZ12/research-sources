"""Read one public LinkedIn post or profile page logged out, or a full profile through the user's own login."""
import argparse
import json
import re
import time
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import quote, unquote, urljoin, urlsplit

from rsrc import envelope as env, http
from rsrc.channels import ego_page
from rsrc.html_markdown import to_markdown

BACKEND = "linkedin-public"
WAIT = "Wait before making another LinkedIn request."
LOGIN_ENV = "RSRC_LINKEDIN_LOGIN"
PACE_MS = 2000
SECTIONS = {"experience": "details/experience/", "education": "details/education/", "posts": "recent-activity/all/"}
REFUSALS = (401, 403, 429, 999)
EMPTY = "Nothing to see for now"
SIDEBARS = ("More profiles for you", "People you may know", "People also viewed", "Who your viewers also viewed",
            "Profile language")
PRONOUNS = re.compile(r"(?:he|she|they|ze|xe)/\w+(?:/\w+)?", re.I)
PREVIEW_AGENT = "facebookexternalhit/1.1"
# Measured Dec 2026: about 1 logged-out post request in 13 gets a script-built page (page key
# d_public_post_jsbeacon) with the same post record but no post card. Its rehydration data names the
# featured thread's activity and the post it carries.
POST_PAGES = ("d_public_post", "d_public_post_jsbeacon")
THREAD = re.compile(r'"threadUrn":\{"threadUrnActivityThreadUrn":\{"activityUrn":\{"activityId":"([0-9]{19})"\}\}\},'
                    r'"rootUrn":"(urn:li:(?:ugcPost|share):[0-9]{19})"')


class Failure(http.HttpError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


RISK = ("LinkedIn forbids automated access and can restrict the account, which is usually someone's real name and "
        "work network.")


def sections(value):
    names = list(dict.fromkeys(name.strip() for name in value.split(",")))
    if not all(name in SECTIONS for name in names):
        raise argparse.ArgumentTypeError(f"choose from {', '.join(SECTIONS)}")
    return names


def target(value):
    try:
        u = urlsplit(value)
        path = unquote(u.path).rstrip("/")
        host_ok = re.fullmatch(r"(?:(?:www|[a-z]{2})\.)?linkedin\.com", u.netloc, re.I | re.ASCII)
        # A slug keeps the post's own letters (ş, é, हिंदी), percent-encoded in the address.
        m = re.fullmatch(r"/posts/[^/\\\s]*?(activity|ugcPost|share)-([0-9]{19})(?:-[\w-]+)?", path, re.ASCII)
        m = m or re.fullmatch(r"/feed/update/urn:li:(activity|ugcPost|share):([0-9]{19})", path)
        if u.scheme == "https" and host_ok and m:
            return m[2], "https://www.linkedin.com" + quote(path, safe="/:") + "/", m[1]
    except ValueError:
        pass
    raise Failure("usage", "This command reads posts. Supply a LinkedIn post or feed update URL.")


def profile_target(value):
    try:
        u = urlsplit(value)
        host_ok = re.fullmatch(r"(?:(?:www|[a-z]{2})\.)?linkedin\.com", u.netloc, re.I | re.ASCII)
        m = re.fullmatch(r"/in/([^/?#]{3,100})", unquote(u.path).rstrip("/"))
        if u.scheme == "https" and host_ok and m:
            return m[1]
    except ValueError:
        pass
    raise Failure("usage", "This command reads profiles. Supply a LinkedIn profile URL (https://www.linkedin.com/in/NAME).")


def register(subparsers):
    p = subparsers.add_parser("linkedin", help="read a LinkedIn post or profile")
    actions = p.add_subparsers(dest="action", required=True)
    read = actions.add_parser("read")
    read.add_argument("url")
    read.set_defaults(run=run)
    profile = actions.add_parser("profile")
    profile.add_argument("url")
    profile.set_defaults(run=run_profile)
    full = actions.add_parser("full", help="headline, work history, connection level: your own LinkedIn login; off by default",
                              description=f"Read a full profile as the LinkedIn account signed in to Ego Lite. "
                                          f"Off until {LOGIN_ENV}=1 is set. {RISK}")
    full.add_argument("url", metavar="URL")
    full.add_argument("--sections", type=sections, default="experience", metavar="LIST",
                      help="comma-separated: experience, education, posts; each is one more page load (default %(default)s)")
    full.set_defaults(run=run_full)


class PostPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.posts = []
        self.people = []
        self.meta = {}
        self.cards = []
        self.page_key = self.title = self.canonical = ""
        self.capture = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self.capture = "json"
        elif tag == "title":
            self.capture = "title"
        elif tag == "link" and attrs.get("rel") == "canonical":
            self.canonical = string(attrs.get("href"))
        elif tag == "meta" and attrs.get("name") in ("pageKey", "como-pk"):
            self.page_key = self.page_key or attrs.get("content") or ""
        elif tag == "meta" and (attrs.get("property") or attrs.get("name")):
            self.meta[attrs.get("property") or attrs.get("name")] = string(attrs.get("content"))
        elif tag == "article" and "main-feed-activity-card" in string(attrs.get("class")).split():
            self.cards.append(attrs)

    def handle_endtag(self, tag):
        if tag in ("script", "title"):
            self.capture = None

    def handle_data(self, data):
        if self.capture == "title":
            self.title += data
        if self.capture == "json":
            try:
                post = json.loads(data)
            except ValueError:
                return
            graph = post.get("@graph") if isinstance(post, dict) else None
            # A profile's Person record sits in the @graph list or, on some pages, under a ProfilePage's mainEntity.
            for record in [post, *(graph if isinstance(graph, list) else [])]:
                if not isinstance(record, dict):
                    continue
                main = record.get("mainEntity")
                for person in (record, main if record.get("@type") == "ProfilePage" else None):
                    if isinstance(person, dict) and person.get("@type") == "Person" and not any(
                            person == seen or (person.get("url") and person.get("url") == seen.get("url"))
                            for seen in self.people):
                        self.people.append(person)
            # LinkedIn labels posts with several schema types (SocialMediaPosting, VideoObject,
            # DiscussionForumPosting). The record that names a post address is the post.
            if isinstance(post, dict) and isinstance(post.get("@type"), str):
                try:
                    target(string(post.get("@id")))
                except Failure:
                    return
                self.posts.append(post)


def string(value):
    return value.strip() if isinstance(value, str) else ""


def timestamp(record):
    value = string(record.get("datePublished"))
    try:
        if datetime.fromisoformat(value).utcoffset() is not None:
            return value
    except ValueError:
        pass
    return None


def author(record):
    person = record.get("author") or record.get("creator")
    return string(person.get("name")) if isinstance(person, dict) else None


def counts(record):
    fields = {"LikeAction": "reactions", "CommentAction": "comments", "ShareAction": "reposts"}
    stats = record.get("interactionStatistic")
    result = {}
    for stat in stats if isinstance(stats, list) else [stats]:
        if isinstance(stat, dict):
            field = fields.get(string(stat.get("interactionType")).rsplit("/", 1)[-1])
            count = stat.get("userInteractionCount")
            if field and type(count) is int and count >= 0:
                result[field] = count
    total = record.get("commentCount")
    if type(total) is int and total >= 0:
        result["comments"] = total
    return result


def refuse(status, headers):
    """Raise for the answers a post and a profile share: LinkedIn's 999 block and HTTP refusals."""
    if status == 999:
        raise http.Blocked(f"LinkedIn refused access (HTTP 999). {WAIT}")
    http.raise_refusal(status, b"", "LinkedIn", WAIT)
    location = headers.get("Location", "").lower()
    if 300 <= status < 400:
        try:
            path = urlsplit(location).path
        except ValueError:
            raise http.Blocked(f"LinkedIn redirected to an unreadable address (HTTP {status}). {WAIT}") from None
        if re.match(r"/(?:login|authwall|uas)(?:/|$)", path):
            raise http.AuthError(f"LinkedIn redirected to sign-in (HTTP {status}). {WAIT}")
    return location


def walls(page):
    wall_title = page.title if page.page_key not in (*POST_PAGES, "public_profile_v3_desktop") else ""
    marker = (page.page_key + " " + wall_title).lower()
    if any(word in page.page_key.lower() for word in ("authwall", "login", "signup")) or re.match(
            r"(linkedin (?:login|sign in)|sign in|log in)", wall_title.strip(), re.I):
        raise http.AuthError(f"LinkedIn returned a sign-in wall. {WAIT}")
    if any(word in marker for word in ("checkpoint", "challenge", "security verification", "captcha")):
        raise http.Blocked(f"LinkedIn returned a challenge. {WAIT}")


def parse(status, headers, body, identity):
    location = refuse(status, headers)
    if 300 <= status < 400:
        if "/signup/cold-join" in location:
            # Measured: LinkedIn sends a logged-out reader here for an ID with no public post.
            raise http.NotFound(f"LinkedIn has no public post with this ID: it redirected to sign-up (HTTP {status}). "
                                "The post is missing or not public.")
        raise http.Blocked(f"LinkedIn redirected the post request (HTTP {status}). {WAIT}")
    page = PostPage()
    text = body.decode("utf-8", "replace")
    page.feed(text)
    page.close()
    walls(page)
    if status in (404, 410):
        raise http.NotFound(f"LinkedIn has no public post at this address (HTTP {status}).")
    if status != 200 or page.page_key not in POST_PAGES or len(page.posts) != 1:
        if body.lstrip().startswith(b"<") and not page.posts and page.page_key not in POST_PAGES:
            raise http.Blocked(f"LinkedIn returned a page without a readable public post (HTTP {status}). {WAIT}")
        raise http.HttpError(f"LinkedIn returned a post page this reader could not parse (HTTP {status}).")
    if page.page_key == "d_public_post_jsbeacon":
        page.cards = [{"data-featured-activity-urn": f"urn:li:activity:{activity}",
                       "data-activity-urn": f"urn:li:activity:{activity}", "data-attributed-urn": root}
                      for activity, root in set(THREAD.findall(text))]
    return post_items(page, identity)


def post_items(page, identity):
    post = page.posts[0]
    try:
        canonical_id, url, _ = target(page.canonical)
        record_id = target(string(post.get("@id")))[0]
    except Failure:
        raise http.HttpError("Post has no identifiable permalink.") from None
    if record_id != canonical_id:
        raise Failure("url_mismatch", "The post data identifies a different post from the page permalink.")
    featured = f"urn:li:activity:{canonical_id}"
    cards = [card for card in page.cards if card.get("data-featured-activity-urn") == featured
             and card.get("data-activity-urn") == featured]
    if len(cards) != 1:
        raise http.HttpError("The page lacks a matching featured post card.")
    if canonical_id != identity and cards[0].get("data-attributed-urn") not in (
            f"urn:li:ugcPost:{identity}", f"urn:li:share:{identity}"):
        raise Failure("url_mismatch", "The public page identifies a different post.")
    text = string(post.get("articleBody")) or string(post.get("description"))
    if not text or not author(post):
        raise http.HttpError("The public page lacks the post body or author.")
    raw = {"kind": "post", "type": post["@type"]}
    for key in ("duration", "transcript", "contentUrl", "embedUrl", "thumbnailUrl"):
        if string(post.get(key)):
            raw[key] = post[key]
    for key, url_key in (("image", "url"), ("caption", "contentUrl")):
        media = post.get(key)
        if isinstance(media, dict) and string(media.get(url_key)):
            raw[key] = media
    engagement = counts(post)
    items = [env.item(id=identity, url=url, author=author(post), text=text, title=string(post.get("headline")) or None,
                      published_at=timestamp(post), engagement=engagement, raw=raw, source="linkedin")]
    comments = post.get("comment")
    for row in comments if isinstance(comments, list) else [comments]:
        if isinstance(row, dict) and string(row.get("text")):
            items.append(env.item(text=string(row["text"]), author=author(row), published_at=timestamp(row),
                                  engagement=counts(row), source="linkedin", raw={"kind": "comment", "post_id": identity}))
    notes = []
    total = engagement.get("comments")
    if total is not None and len(items) - 1 < total:
        notes.append(f"The public page supplied {len(items) - 1} of {total} comments.")
    if not items[0]["published_at"]:
        notes.append("The page supplied no exact publication time.")
    return items, notes


def run(args, ctx):
    transport = http.single_hop_transport if ctx.transport is http.urllib_transport else ctx.transport
    client = http.Client(min_interval=3, max_requests=1, transport=transport)
    start = time.monotonic()
    items, notes, attempts, error = [], [], [], None
    try:
        identity, _, kind = target(args.url)
        # Read by ID: a /posts/ address answers 404 when its slug is inexact, while the ID still resolves.
        url = f"https://www.linkedin.com/feed/update/urn:li:{kind}:{identity}/"
        status, headers, body = client.request_with_headers("GET", url, {"User-Agent": "research-sources"})
        items, notes = parse(status, headers, body, identity)
    except http.HttpError as exc:
        error = env.error(exc.code, str(exc))
    if client.requests_made:
        attempts.append(env.attempt(BACKEND, error["code"] if error else "ok", 1, env.elapsed_ms(start)))
    input_ = None if error and error["code"] == "usage" else {"url": args.url}  # as env.usage leaves it
    return env.envelope("linkedin", "read", input_, BACKEND if attempts else None, items, error=error,
                        meta={"attempts": attempts, "notes": notes})


def listed(value):
    """JSON-LD gives a lone record as an object and several as a list."""
    return value if isinstance(value, list) else [value] if value else []


def parse_profile(status, headers, body, slug):
    refuse(status, headers)
    if 300 <= status < 400:
        raise http.Blocked(f"LinkedIn redirected the profile request (HTTP {status}). {WAIT}")
    page = PostPage()
    page.feed(body.decode("utf-8", "replace"))
    page.close()
    walls(page)
    if status in (404, 410):
        raise http.NotFound(f"LinkedIn has no public profile at this address (HTTP {status}). "
                            "The profile is missing or hidden from logged-out readers.")
    if status >= 500 or not body.lstrip().startswith(b"<"):
        raise http.HttpError(f"LinkedIn failed to answer the profile request (HTTP {status}).")
    if status != 200 or page.page_key != "public_profile_v3_desktop" or len(page.people) > 1:
        if page.page_key != "public_profile_v3_desktop":
            raise http.Blocked(f"LinkedIn returned a page without a readable public profile (HTTP {status}). {WAIT}")
        raise http.HttpError(f"LinkedIn returned a profile page this reader could not parse (HTTP {status}).")
    # Profiles with public posts carry no Person record; the summary line in the meta description always appears.
    person = page.people[0] if page.people else {}
    try:
        named = {profile_target(value).lower() for value in (page.canonical, page.meta.get("og:url", ""),
                                                             string(person.get("url"))) if value}
        canonical = profile_target(page.canonical or page.meta.get("og:url") or string(person.get("url")))
    except Failure:
        raise http.HttpError("The profile page has no identifiable address.") from None
    if named != {slug.lower()}:
        raise Failure("url_mismatch", "The public page identifies a different profile.")
    summary = summary_fields(page.meta.get("description", ""))
    name = string(person.get("name")) or summary.get("name")
    if not name or not (person or summary):
        # A country host can write the summary in its own language, which this reader does not parse.
        raise http.HttpError("The public profile lacks a name, or a profile record or English summary line.")
    address = person.get("address") if isinstance(person.get("address"), dict) else {}
    jobs = [{"name": string(org.get("name")) or None, "url": string(org.get("url")) or None,
             "location": string(org.get("location")) or None}
            for org in listed(person.get("worksFor")) if isinstance(org, dict)]
    jobs = [job for job in jobs if (job["name"] or "").strip("-") or job["url"]]
    if not jobs and summary.get("experience"):
        jobs = [{"name": summary["experience"], "url": None, "location": None}]
    schools = []
    for org in listed(person.get("alumniOf")):
        if isinstance(org, dict):
            role = org.get("member") if isinstance(org.get("member"), dict) else {}
            schools.append({"name": string(org.get("name")) or None, "url": string(org.get("url")) or None,
                            "start": role.get("startDate"), "end": role.get("endDate")})
    schools = [school for school in schools if any(school.values())]
    if not schools and summary.get("education"):
        schools = [{"name": summary["education"], "url": None, "start": None, "end": None}]
    image = person.get("image") if isinstance(person.get("image"), dict) else {}
    raw = {"kind": "profile", "location": string(address.get("addressLocality")) or summary.get("location"),
           "works_for": jobs, "education": schools, "connections": summary.get("connections"),
           "image": string(image.get("contentUrl")) or page.meta.get("og:image") or None}
    engagement = {}
    for stat in listed(person.get("interactionStatistic")):
        count = stat.get("userInteractionCount") if isinstance(stat, dict) else None
        if string(stat.get("interactionType") if isinstance(stat, dict) else "").endswith("/FollowAction") \
                and type(count) is int and count >= 0:
            engagement["followers"] = count
    notes = ["A logged-out profile page shows no headline, and names only the first school; "
             "other education entries carry years only."]
    if not person:
        notes.append("This page has no structured profile record: company, school and location come from its "
                     "one-line summary, without dates, and the follower count is missing.")
    item = env.item(id=canonical, url=f"https://www.linkedin.com/in/{quote(canonical, safe='')}", author=name,
                    title=string(page.meta.get("og:title")) or None,
                    text=to_markdown(string(person.get("description")).replace("\n", "<br>")) or summary.get("about"),
                    engagement=engagement, raw=raw, source="linkedin")
    return [item], notes


def summary_fields(description):
    """Split LinkedIn's profile summary: "About… · Experience: X · Education: Y · Location: Z ·
    500+ connections on LinkedIn. View NAME’s profile on LinkedIn, …". The last segment is LinkedIn's own."""
    parts = [part.strip() for part in description.split(" · ")]
    tail = re.match(r"([\d,]+\+?) connections? on LinkedIn\.(?: View (.+?)['’]s? profile on LinkedIn)?", parts[-1])
    if not tail:
        return {}
    fields = {"connections": tail[1]}
    if tail[2]:
        fields["name"] = tail[2].strip()
    labeled = [index for index, part in enumerate(parts[:-1]) if re.match(r"(Experience|Education|Location): ", part)]
    for index in labeled:
        key, _, value = parts[index].partition(": ")
        if value.strip(" ·-"):
            fields[key.lower()] = value.strip()
    about = " · ".join(parts[:labeled[0] if labeled else -1]).strip()
    if about:
        fields["about"] = about
    return fields


def regional_copy(status, headers, slug):
    """The address of a redirect to the same profile on a country host, else None."""
    if status not in (301, 302, 303, 307, 308):
        return None
    location = next((value for key, value in headers.items() if key.lower() == "location"), "")
    try:
        location = urljoin("https://www.linkedin.com/", location)
        regional = re.fullmatch(r"(?!www\.)[a-z]{2}\.linkedin\.com", urlsplit(location).netloc, re.I | re.ASCII)
        if regional and profile_target(location).lower() == slug.lower():
            return f"https://{regional[0].lower()}/in/{quote(slug, safe='')}"
    except (Failure, ValueError):
        pass
    return None


def run_profile(args, ctx):
    transport = http.single_hop_transport if ctx.transport is http.urllib_transport else ctx.transport
    client = http.Client(min_interval=3, max_requests=2, transport=transport, sleep=ctx.sleep)
    start = time.monotonic()
    items, notes, attempts, error = [], [], [], None
    try:
        slug = profile_target(args.url)
        url = f"https://www.linkedin.com/in/{quote(slug, safe='')}"
        # Measured Nov 2026: LinkedIn answers a link-preview crawler with the public profile and other agents with 999.
        status, headers, body = client.request_with_headers("GET", url, {"User-Agent": PREVIEW_AGENT})
        moved = regional_copy(status, headers, slug)
        if moved:
            # Some members' profiles live on a country host (in.linkedin.com); the same profile, one more request.
            status, headers, body = client.request_with_headers("GET", moved, {"User-Agent": PREVIEW_AGENT})
        items, notes = parse_profile(status, headers, body, slug)
    except http.HttpError as exc:
        error = env.error(exc.code, str(exc))
    if client.requests_made:
        attempts.append(env.attempt(BACKEND, error["code"] if error else "ok", client.requests_made,
                                    env.elapsed_ms(start)))
    input_ = None if error and error["code"] == "usage" else {"url": args.url}  # as env.usage leaves it
    return env.envelope("linkedin", "profile", input_, BACKEND if attempts else None, items, error=error,
                        meta={"attempts": attempts, "notes": notes})


def lines(text):
    """Nonempty lines, once each in a row: LinkedIn repeats some for screen readers. Text it folds
    behind "… more" is on the page in full, so that label goes too."""
    rows = [row.strip(" \t\r\u200b") for row in text.split("\n")]
    rows = [row for row in rows if row and row not in ("… more", "…more")]
    return [row for i, row in enumerate(rows) if i == 0 or row != rows[i - 1]]


def page_failure(page):
    """The (code, message) a page stops or fails with, else None."""
    path = page["path"]
    if page["wall"]:
        detail = page["notice"] or f"{path}, HTTP {page['status']}"
        if page["status"] == 429 or re.search("too many requests|commercial use limit", detail, re.I):
            return "rate_limited", f"LinkedIn limited this account ({detail}). Stop LinkedIn for this session."
        if page["login"] or re.match(r"/(login|uas|authwall|signup)(/|$)", path):
            return "auth_failed", f"LinkedIn asked for a sign-in ({detail}). Stop LinkedIn; sign in to it in Ego Lite, then rerun."
        return "blocked", f"LinkedIn showed a check or limit page ({detail}). Stop LinkedIn for this session."
    if page["name"] == "profile" and (path.startswith("/404") or page["status"] == 404):
        return "not_found", "LinkedIn has no profile at this address."
    if not page["ready"]:
        return "upstream_error", f"The LinkedIn {page['name']} page did not load (at {path}); the page may have changed."
    return None


def full_item(page):
    top = lines(page["top"])
    name = re.sub(r"^\(\d+\+?\) ", "", page["title"]).split(" | ")[0].strip()
    if not name or not top or top[0] != name:
        raise Failure("upstream_error", "The LinkedIn profile has no readable name card; the page may have changed.")
    degree = next((i for i, row in enumerate(top) if re.fullmatch(r"· (1st|2nd|3rd\+?)", row)), None)
    head = top[(degree or 0) + 1:]
    contact = next((i for i, row in enumerate(head) if row == "Contact info"), None)
    before = [row for row in head[:contact] if row != "·" and not PRONOUNS.fullmatch(row)] if contact is not None else []
    joined = "\n".join(top)
    followers = re.search(r"^([\d,]+) followers$", joined, re.M)
    connections = re.search(r"^([\d,]+\+?)\s+connections?$", joined, re.M)
    about = next((rows[1:] for rows in map(lines, page["cards"]) if rows[:1] == ["About"]), [])
    slug = unquote(page["path"]).strip("/").removeprefix("in/")
    raw = {"kind": "profile", "connection": top[degree].removeprefix("· ") if degree is not None else None,
           "invite_pending": any(re.match(r"pending\b", label, re.I) for label in page["buttons"]),
           "location": before[-1] if len(before) > 1 else None,
           "connections": connections[1] if connections else None}
    return env.item(id=slug, url=f"https://www.linkedin.com/in/{quote(slug, safe='')}", author=name,
                    title=before[0] if before else None, text="\n".join(about) or None, raw=raw, source="linkedin",
                    engagement={"followers": int(followers[1].replace(",", ""))} if followers else {})


def content(rows):
    """The rows before LinkedIn's sidebar of other members, or its footer."""
    for i, row in enumerate(rows):
        if row in SIDEBARS or rows[i:i + 2] == ["About", "Accessibility"]:
            return rows[:i]
    return rows


def section_entries(page):
    """One text per job or school; the whole section as one text where LinkedIn does not mark entries."""
    rows = lines(page["text"])
    if rows[:1] != [page["name"].capitalize()]:
        raise Failure("upstream_error", f"The LinkedIn {page['name']} section is not readable; the page may have changed.")
    if page["entries"]:
        return ["\n".join(lines(entry)) for entry in page["entries"]]
    rows = content(rows[1:])
    if not rows:
        raise Failure("upstream_error", f"The LinkedIn {page['name']} section came back empty; the page may have changed.")
    return [] if rows[0] == EMPTY else ["\n".join(rows)]


def post_texts(page):
    """The posts on an activity page, which gives them no link or date. Each starts with a "Feed post" heading."""
    posts = [body for post in page["posts"] if (body := "\n".join(lines(post)[1:]))]
    if not posts and EMPTY not in lines(page["text"]):
        raise Failure("upstream_error", "The LinkedIn activity page is not readable; the page may have changed.")
    return posts


def run_full(args, ctx):
    try:
        slug = profile_target(args.url)
    except Failure as exc:
        return env.usage("linkedin", "full", str(exc))
    inputs = {"url": args.url, "sections": args.sections}
    if ctx.environ.get(LOGIN_ENV, "").strip() != "1":
        return env.envelope("linkedin", "full", inputs, None, [], meta={"attempts": [], "notes": []}, error=env.error(
            "config", f"Off by default. This reads LinkedIn as the user's own account. {RISK} Only if the user accepts that, "
                      f"set {LOGIN_ENV}=1 and rerun. `rsrc linkedin profile` needs no account."))
    request = {"slug": slug, "sections": [[name, SECTIONS[name]] for name in args.sections], "refusals": REFUSALS}
    answer, failure, attempt = ego_page.load(ctx, request, "LinkedIn", PACE_MS)
    items, notes = [], []
    try:
        for page in answer["pages"] if answer else []:
            if problem := page_failure(page):
                raise Failure(*problem)
            if page["name"] == "profile":
                items.append(full_item(page))
                if items[0]["id"].lower() != slug.lower():
                    notes.append(f"LinkedIn redirected {slug} to {items[0]['id']}.")
            elif page["name"] == "posts":
                items += [env.item(text=text, source="linkedin", raw={"kind": "post", "profile": items[0]["id"]})
                          for text in post_texts(page)]
                notes.append("Posts are the recent ones on the activity page, reposts included, without links or exact dates.")
            else:
                items[0]["raw"][page["name"]] = section_entries(page)
        if answer and not failure and len(answer["pages"]) != 1 + len(args.sections):
            failure = "upstream_error", "The LinkedIn read ended before every section loaded."
    except Failure as exc:
        # A page that could not be read must not hide that LinkedIn stopped the account on a later one.
        stop = next((page_failure(page) for page in answer["pages"] if page["wall"]), None)
        failure = stop or (exc.code, str(exc))
    if failure:
        attempt["outcome"] = failure[0]
    return env.envelope("linkedin", "full", inputs, ego_page.BACKEND, items, meta={"attempts": [attempt], "notes": notes},
                        error=env.error(*failure) if failure else None)
