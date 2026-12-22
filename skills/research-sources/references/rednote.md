# RedNote (Xiaohongshu)

RedNote commands use the rednote.com account signed in to Ego Lite. When a command or `rsrc check rednote` says it is signed out, ask the user to sign in there with **a side account**: RedNote can warn or ban the account even for reads. Keep volume low. A mainland session on xiaohongshu.com is untested.

`rsrc check rednote` loads Explore once and reports whether Ego Lite is signed in. A bare `rsrc check` skips RedNote.

## Search

`rsrc rednote search QUERY [--sort general|latest|likes|comments|saves] [--limit 20] [--since YYYY-MM-DD]`

- Search returns up to 40 notes in RedNote's order. The defaults are `general` and 20 notes. Each item has the title, author, publication time, engagement and a URL for `read`. Search returns no body text or comments.
- `published_at` comes from the first eight hex digits of the note ID. `--since` drops older notes after search, starting at midnight UTC. `meta.notes` counts the drops. Fewer than `--limit` can remain.
- RedNote rounds some counts. For example, `1.2万` appears as `12000` in `engagement` and as `1.2万` in `raw.counts`. An unreadable count is `null`.

## Read

`rsrc rednote read URL [--comments 20]`

Pass the full URL from search, in quotes. Keep `xsec_token` in the query string. A bare ID, a URL without the token or an `xhslink.com` short link returns `usage`.

- The first item is the note. `title` and `text` are the originals. `raw.translation` holds RedNote's machine translation when available. `raw.media` lists image URLs. `rsrc` does not read text in images. For `raw.type: video`, it returns neither the video file nor its speech.
- Top-level comments follow the note. `--comments` allows 0 to 50 and defaults to 20. `raw.reply_count` counts replies, but `raw.replies` holds only the replies RedNote loaded inline. Comments and replies use the note URL.

## Request limits and errors

Each command opens Explore in a temporary Ego task space and closes it at the end. `rsrc` waits at least two seconds between actions. RedNote can load several answers for one action.

- Search types into the search box, optionally clicks a sort filter and scrolls at most twice. It reads at most two pages of results for the chosen sort. `meta.truncated` is `request_cap` if those two pages fall short of `--limit` and RedNote has more.
- Read opens the note inside Explore and scrolls at most five times for six comment pages. If that cap cuts the comments short, `meta.truncated` is `request_cap`.
- `blocked` includes verification pages, captchas and HTTP 403, 429, 461 or 471. On `blocked`, `rate_limited` or `auth_failed`, stop all RedNote commands, login checks and RedNote pages in Ego Lite. Do not retry. On `auth_failed`, ask the user to sign in, and rerun once they say it is done.
- `not_found` means the note is missing or private. `url_mismatch` means RedNote returned another note. If `upstream_error` says the page may have changed, report it rather than retrying.
