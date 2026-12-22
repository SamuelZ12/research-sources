# Instagram

Search, counts and comments use the Instagram account signed in to Ego Lite. Use a spare account. Access is read-only, but Instagram sees the requests as that account. Keep volume low. Per question, run at most 3 searches and 5 reads with comments. Stop Instagram for the session at the first captcha or rate limit.

rsrc opens pages in Ego Lite's default profile. If Instagram is signed in to another profile, the user sets `RSRC_EGO_PROFILE` to that profile's ID. Do not set it yourself.

## Search

`rsrc instagram search QUERY [--limit 24] [--since YYYY-MM-DD]` returns up to 48 posts in Instagram's keyword search order. Cite the URLs in `items`.

- Each item has the shortcode, URL, author handle, UTC publish time and caption when available. `raw.kind` is `post`, `carousel` or `reel`. `raw.pk` is the numeric media ID as a string.
- `engagement` includes the available likes, comments and views. Hidden likes and views are omitted.
- `--since` drops older posts after the search. `meta.notes` reports how many. Fewer than `--limit` can remain.
- Search returns no comment text or media files. Use `instagram read` on the posts you choose.

## Read

`rsrc instagram read URL [--download DIR] [--comments 20]` accepts public Instagram links with `/p/`, `/reel/`, `/reels/`, `/tv/` or `/video/` paths. A handle before `/p/` or `/reel/` is optional. The command drops tracking parameters.

Every read gets Instagram's public preview and submits the canonical post URL to the third-party FastDL site in a temporary Ego Lite task space. FastDL availability affects every read.

- The first item contains the shortcode, canonical URL, author handle and public caption. Instagram can shorten or omit the caption. `raw.thumbnail` holds the preview image when supplied. The links in `raw.media` expire.
- `--download DIR` uses `curl` to save files in a new folder under DIR. Each file has an absolute `raw.media[].path`. For a reel explanation, inspect the saved video. There is no transcript or audio analysis.
- By default, the command tries to add the post's publish time, engagement counts and 20 top-level comments. Comments follow the post. Each has the post URL, commenter's handle, time, text, likes, `raw.kind: comment` and `raw.reply_count`. Replies are not included.
- If Ego Lite is signed out or blocked, the default read keeps the public post and adds a note. Check `meta.attempts` even when `error` is null. With an explicit `--comments 1` through `--comments 100`, the same failure returns an error and keeps the post.
- `--comments 0` skips the Instagram login, counts and comments. The public read still needs Ego Lite for FastDL.

## Request limits

Signed-in commands open one Instagram page in a temporary Ego Lite task space. Page loads, scrolls and in-page requests start at least 1.5 seconds apart. Search scrolls at most once for a second page. A comment read requests media details and up to 10 comment pages. Downloads make one request per file, limited to 512 MiB and 180 seconds each.

`rsrc check instagram` probes one public post and its FastDL media links, then checks the Instagram login in Ego Lite. It downloads no files. A bare `rsrc check` skips Instagram.

## Errors on Instagram

- `usage` or `url_mismatch`: verify the post address and flags.
- `not_found`: the post or its media is missing or private.
- `blocked`, `rate_limited` or `auth_failed`: stop all Instagram commands and Instagram pages in Ego Lite for the session. Do not retry. For `auth_failed`, ask the user to sign in to Instagram in Ego Lite, and rerun once they say it is done.
- `upstream_error`: FastDL may have failed or Instagram's response may have changed. Report the failure.
