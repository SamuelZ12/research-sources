---
name: research-sources
description: Use for direct reads or searches web search misses on X/Twitter, LinkedIn posts and profiles, Instagram posts, reels and comments, TikTok videos, comments and transcripts, RedNote (Xiaohongshu) notes and comments, Reddit and Hacker News, YouTube videos and transcripts, or Apple App Store reviews. Also checks which sources work.
---

# research-sources (`rsrc`)

`rsrc` is read-only. For GitHub, use the `gh` CLI. Web search covers everything else.

Run `rsrc …` or, without an install, `uvx research-sources …`. Bare `rsrc` lists commands and local tools without contacting sites. `rsrc --version` prints the version. Use `meta.help` for syntax before calling `--help`. Spell out flags.

## Pick the channel

For searches, start with `--brief` to skip duplicate source data. For a specific set of fields use `--fields url,title,author,text` instead. Include `url` for citations. Omit both for full source records, media or complete transcripts. A `text_chars` beside a preview gives the original size. Only the first 1,000 characters are shown.

Before your first command on a channel, read that channel's file. The files are in `references/`, next to this file. Each one says what the commands return, what they leave out, and the request limits that protect the user's accounts.

| Question | Command | Read first |
|---|---|---|
| What people on X think about a topic | `rsrc x search QUERY --since YYYY-MM-DD` | `references/x.md` |
| A specific x.com or twitter.com post or article | `rsrc x read URL_OR_ID [URL_OR_ID …]` | `references/x.md` |
| A self-thread: every post the author chained under one post | `rsrc x thread URL_OR_ID` | `references/x.md` |
| Replies to a post | `rsrc x replies URL_OR_ID [--rank likes\|recency] [--limit 100]` | `references/x.md` |
| Who an X account is and what it posts | `rsrc x timeline HANDLE_OR_URL [--limit 20]` | `references/x.md` |
| What people on Reddit say about a topic | `rsrc reddit search QUERY [--subreddit NAME] [--time hour\|day\|week\|month\|year\|all] [--sort relevance\|hot\|top\|new\|comments] [--limit 25] [--with-comments [N]]` (default past month, relevance) | `references/reddit.md` |
| What is hot on Reddit, or in one community, today or over a period | `rsrc reddit top [SUBREDDIT] [--time hour\|day\|week\|month\|year\|all] [--limit 25]` (default r/popular, past day) | `references/reddit.md` |
| One Reddit thread or focused comment | `rsrc reddit read URL_OR_ID [--sort top\|best\|new\|controversial\|old\|qa] [--comments 50] [--backend ego-browser\|reddit-chrome\|arctic-shift]` | `references/reddit.md` |
| Hacker News stories on a topic | `rsrc hn search QUERY --since YYYY-MM-DD [--until YYYY-MM-DD] [--sort relevance\|date] [--limit 30]` | `references/hn.md` |
| One Hacker News thread, with up to 1000 comments | `rsrc hn read URL_OR_ID [--comments 50]` | `references/hn.md` |
| YouTube videos on a topic | `rsrc youtube search QUERY [--limit 10]` | `references/youtube.md` |
| One YouTube video: its details and its transcript | `rsrc youtube read URL_OR_ID [--words 5000]` | `references/youtube.md` |
| App Store listings and written reviews in a storefront | `rsrc appstore search NAME [--country CC]`, `rsrc appstore read ID_OR_URL_OR_NAME [--country CC] [--sort helpful] [--limit N] [--max-requests N]` | `references/appstore.md` |
| A public LinkedIn post and its comments | `rsrc linkedin read URL` | `references/linkedin.md` |
| Who a LinkedIn profile belongs to: name, company, location, first school, followers | `rsrc linkedin profile URL` | `references/linkedin.md` |
| Instagram posts and reels on a topic | `rsrc instagram search QUERY [--limit 24] [--since YYYY-MM-DD]` | `references/instagram.md` |
| A public Instagram post or reel, its media, counts and top-level comments | `rsrc instagram read URL [--download DIR] [--comments 20]` | `references/instagram.md` |
| TikTok videos on a topic | `rsrc tiktok search QUERY [--limit 12] [--since YYYY-MM-DD]` | `references/tiktok.md` |
| One TikTok video: its details, transcript and top-level comments | `rsrc tiktok read URL_OR_ID [--comments 20] [--words 5000]` | `references/tiktok.md` |
| RedNote (Xiaohongshu) notes on a topic | `rsrc rednote search QUERY [--sort general\|latest\|likes\|comments\|saves] [--limit 20] [--since YYYY-MM-DD]` | `references/rednote.md` |
| One RedNote note with comments and inline replies | `rsrc rednote read URL [--comments 20]` (full URL from search) | `references/rednote.md` |
| Which channels work right now | `rsrc check [CHANNEL …]` | "Act on the result" below |

No command searches several sites at once. For "what are people saying about TOPIC lately", choose channels by question from the table. Nothing merges, ranks or filters across channels: each list is that site's own results in that site's order. For "A vs B", search each side.

## Read the envelope

Each lookup prints one JSON object. `meta.returned` counts rows, not total matches. HN search can give `meta.matches` or `meta.estimated_matches`. HN reads give `meta.readable_comments`. Apple may supply `meta.storefront_review_count`. `meta.help` can suggest a read command. Substitute the returned ID or URL.

- `ok`, `error` (`null` or `{"code", "message"}`), and `items`. By default each item has `id`, `url`, `title`, `author`, `published_at`, `text`, `source`, `engagement` and `raw`. A missing top-level item field is `null`. Engagement counts are live.
- `meta.sources` (`check` only): the outcome per channel, `ok` or an error code. `ok` can be true while some channels failed, so read every entry.
- `meta.failed` (`x read`): `{"input", "code", "message"}` per post that could not be read. The other posts still came back. While at least one post comes back, `error` stays `null` and the exit is `0`. Only when every post fails does `error` carry the first failure (exit `1`, or `2` for `usage`). A rate limit overrides partial success: the command exits 1 and keeps the posts read so far.
- `meta.rejected`: `{"url", "reason"}` items dropped as `blocked_page` or `url_mismatch`. Never quote them.
- `meta.truncated: "request_cap"`: the request budget ran out. Check `error` and which items arrived before you use a partial answer.
- `meta.truncated: "rate_limited"` (signed-in X): the account's request reserve ran out partway. The items are partial, and the next search or timeline on that account waits until `meta.retry_at`.
- `meta.notes`: upstream notes, for example `N post(s) outside their date window dropped`. A note that a newer `rsrc` is out ends with the command that updates it: run it.
- On a failure midway, partial results stay in `items` and are usable.

**Cite only URLs this tool returned in `items`** (a YouTube one may gain a `&t=` timestamp). An x.com URL from anywhere else (Grok, a web page, a summary) gets checked with `rsrc x read` before you quote or count it.

## Act on the result

| Exit | Meaning | Action |
|---|---|---|
| `0` | At least one item | Use `items`. Still check `meta.failed`, `meta.truncated`, `meta.sources` for `check`, and `raw.transcript.status` for `youtube read` and `tiktok read` |
| `66` | Ran fine, zero items | Check `meta.truncated` first. A capped zero is inconclusive. Otherwise report zero for that query or window |
| `2` | `usage` or `config` (may include App Store candidates) | See `error.code` below |
| `1` | Runtime failure | See `error.code` below. Use any partial `items` |

The channel's file lists the messages that change an action below. Check it before you rerun.

| `error.code` | Action |
|---|---|
| `usage` | Use `error.message` and `meta.help` to fix the arguments and rerun once |
| `config` | Stop that channel. Ask the user to apply the exact fix the message prints (for example a `chmod`, a missing program or cookie). Do not apply it yourself |
| `auth_failed` | Stop that channel (scope below). Ask the user to sign in again on the route the channel's file names |
| `rate_limited` | Stop that channel for the period below. Never retry or route around the stop |
| `blocked` | Access was refused or the source returned a block page. Treat it as unreadable (scope below) |
| `url_mismatch` | The returned item or storefront did not match the request. Discard it |
| `not_found` | Report what the source could establish for this account or storefront. Include the specific reason when supplied |
| `upstream_error` | Rerun once. If it repeats, report the channel as failing |
| `network_error` | Rerun once. If it repeats, report the channel as unreachable |
| `timeout` | Report it. Rerun once only if the question needs that channel |

**Stop scope.** A stop lasts for the session, with two exceptions: signed-in X gives a retry time, or the user says they finished the sign-in, human check or setup fix you asked for. Then rerun once.

- **X.** Use the envelope's `backend` to identify which backend stopped. A stop from FxTwitter (`search`, `read`, `thread`, `replies` or `timeline`) ends all `rsrc x`. After a signed-in X backend stops, stop search and timeline on that account. For `rate_limited` with `meta.retry_at`, never retry or route around it before that time. You may rerun after it. Without `retry_at`, stop for the session. `x read` and `x replies` may verify specific URLs, and never stand in for a search. `blocked` on `x read` or `check --live-x` covers that one post only.
- **Reddit.** `rate_limited` or `blocked` stops all Reddit access: `rsrc reddit` and any Reddit page in Ego or the rsrc Chrome window, which share the same browser and account.
- **YouTube.** `rate_limited` or `blocked` stops all `rsrc youtube`, search and `check youtube` included. A `source_blocked` transcript status counts as `blocked`.
- **LinkedIn.** `blocked`, `rate_limited` or `auth_failed` stops LinkedIn access, including `check linkedin` and a bare `rsrc check`, which read a public post.
- **Instagram.** `blocked`, `rate_limited` or `auth_failed` stops all `rsrc instagram`, `check instagram` and Instagram pages in Ego Lite. Check `meta.attempts` even on a successful read. Search and comments act as the signed-in account. Per question, run at most 3 searches and 5 reads with comments. Use `--comments 0` for a public read without a login.
- **TikTok.** `blocked`, `rate_limited` or `auth_failed` stops all `rsrc tiktok` and `check tiktok`, and any TikTok page in Ego Lite, which uses the same account. A `caption_refused` transcript status comes from TikTok's file server, which sees no account, and does not stop the channel.
- **RedNote.** `blocked`, `rate_limited` or `auth_failed` stops all `rsrc rednote`, `check rednote` and any RedNote page in Ego Lite.
- **Hacker News and the App Store.** `rate_limited` stops the whole channel.

**Check.** After an unexpected failure, check the affected channel by name. Skip channels already stopped. A bare `rsrc check` probes a public LinkedIn post, a public App Store search, the HN front page, YouTube metadata through yt-dlp, local X settings and the local Ego Lite connection (without Ego Lite, the saved Chrome connection if there is one, else one archived Reddit thread from Arctic Shift). `--live-x` adds a public post read, and a FxTwitter search if FxTwitter is in the search order. It never proves signed-in X search. `--live-reddit` adds a Reddit search page in Ego Lite or the configured Chrome. `rsrc check instagram` probes one public post and its FastDL media links, then checks the Instagram login in Ego Lite. `rsrc check tiktok` loads one TikTok page in Ego Lite and checks the login. `rsrc check rednote` loads Explore in Ego Lite and checks the RedNote login. The bare check skips Instagram, TikTok and RedNote.
