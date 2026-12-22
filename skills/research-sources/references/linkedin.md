# LinkedIn

`rsrc linkedin read URL` reads a public post permalink or feed update URL. `rsrc linkedin profile URL` reads a public profile (`/in/NAME`). Each works without setup and makes one logged-out HTTPS request. LinkedIn's terms restrict automated access. Never switch to a signed-in route.

`rsrc linkedin profile` does not search. Find the profile URL with web search first (`site:linkedin.com/in "NAME" COMPANY`), then read it.

## Profiles

The one item has the name in `author`, the About text (cut short by LinkedIn) in `text`, followers in `engagement`, and in `raw`: `location`, `works_for` (current and past companies with a name or link), `education` (school, and start and end as a year or year-month), `connections` (a string such as `"500+"`) and `image`.

- The logged-out page has no headline, no job titles and no dates on jobs. Only the first school has a name; later ones carry years only.
- The read identifies itself as a link-preview crawler, because LinkedIn answers other logged-out clients with HTTP 999. LinkedIn can close this route without notice; then the command fails with `blocked`.
- Some pages have no structured record. Then `works_for`, `education` and `location` come from the page's one-line summary, without dates or links, and followers are missing; `meta.notes` says so.
- `works_for` keeps LinkedIn's order, which usually puts the current company first. Do not call it a job history.

## Posts

Item one contains the post text and available counts. Later items are public comments.

- Quote the page's `published_at` when present.
- Check `meta.notes` for a missing publication time and for the number of comments returned out of the reported total.
- Video transcripts and durations, when supplied, are in `raw`.
- Media links from the public page are in `raw` when supplied. Use `raw.image.url` for a post image and `raw.contentUrl`, `raw.embedUrl`, `raw.thumbnailUrl`, and `raw.caption.contentUrl` for video media. Signed links can expire.

## Errors on LinkedIn

- `usage`: check the post address.
- `not_found`: report that LinkedIn has no public post with that ID. The post is missing or not public.
- `url_mismatch`: discard the answer and verify the address.
- `blocked`, `rate_limited` or `auth_failed`: stop LinkedIn access for the session and report it. `rsrc` never uses a LinkedIn login, so do not ask for a sign-in.
- `network_error` or `upstream_error`: report the read failure.
