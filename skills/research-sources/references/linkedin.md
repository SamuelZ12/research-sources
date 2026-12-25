# LinkedIn

`rsrc linkedin read URL` reads a public post permalink or feed update URL. `rsrc linkedin profile URL` reads a public profile (`/in/NAME`). Both work without setup, over logged-out HTTPS. A post takes one request. A profile takes a second when LinkedIn redirects it to a country host. `rsrc linkedin full URL` reads more of a profile through the user's own login, and is off by default. LinkedIn's terms restrict automated access.

`rsrc linkedin profile` does not search. Find the profile URL with web search first (`site:linkedin.com/in "NAME" COMPANY`), then read it.

## Profiles

The one item has the name in `author`, the About text (cut short by LinkedIn) in `text`, followers in `engagement`, and in `raw`: `location`, `works_for` (current and past companies with a name or link), `education` (school, and start and end as a year or year-month), `connections` (a string such as `"500+"`) and `image`.

- The logged-out page has no headline, no job titles and no dates on jobs. Only the first school has a name; later ones carry years only.
- The read identifies itself as a link-preview crawler, because LinkedIn answers other logged-out clients with HTTP 999. LinkedIn can close this route without notice; then the command fails with `blocked`.
- Some pages have no structured record. Then `works_for`, `education` and `location` come from the page's one-line summary, without dates or links, and followers are missing; `meta.notes` says so.
- `works_for` keeps LinkedIn's order, which usually puts the current company first. Do not call it a job history.

## Full profiles, through the user's login

Use `rsrc linkedin full` only when the question needs what `profile` lacks. It acts as the LinkedIn account signed in to Ego Lite, usually the user's real name and work network, and LinkedIn can restrict it.

- It fails with `config` until `RSRC_LINKEDIN_LOGIN=1` is set. Only the user turns it on: explain the risk and ask. Never set it yourself.
- One person at a time. Never loop over a list of people. The profile and each section cost one page load, so name only the sections you need.
- The first item has the headline in `title`, the About text in `text`, and in `raw`: `connection` (`1st`, `2nd`, `3rd`, or `null` when LinkedIn shows none, as on the user's own profile), `invite_pending`, `location`, `connections`, and `experience` and `education` as lists of text blocks. One block is one job where LinkedIn marks them, else the whole section.
- With `posts`, each recent post follows as an item with `raw.kind: "post"`. Its text starts with the author and a relative age such as `2d`. Do not attribute a repost's text to the profile owner. There is no link or exact date, so do not cite a post from here: find its URL and use `rsrc linkedin read`.
- The user's profile viewing setting on LinkedIn decides whether the person sees who visited.
- It expects LinkedIn in English.

## Posts

- Quote the page's `published_at` when present.
- Check `meta.notes` for a missing publication time and for the number of comments returned out of the reported total.
- Video transcripts and durations, when supplied, are in `raw`.
- Media links from the public page are in `raw` when supplied. Use `raw.image.url` for a post image and `raw.contentUrl`, `raw.embedUrl`, `raw.thumbnailUrl`, and `raw.caption.contentUrl` for video media. Signed links can expire.

## Errors on LinkedIn

- `blocked`, `rate_limited` or `auth_failed`: stop LinkedIn access for the session and report it. On `read` and `profile`, do not ask for a sign-in: they use no login, and never switch to `full` to get around the stop. On `full`, if the message names a sign-in or security check, ask the user to finish it in Ego Lite. A rate or use limit has nothing to finish: just stop.
