# Source reference

This page has the full command syntax, what each source needs, and what each source returns and omits. `rsrc <channel> <action> --help` lists every flag. The [`research-sources` skill](../skills/research-sources/SKILL.md) gives an agent the same facts.

## Commands

| Channel | Commands |
|---|---|
| X | `rsrc x connect [--cdp ENDPOINT]`, `rsrc x search QUERY [--since YYYY-MM-DD] [--limit N] [--backend BACKEND]`, `rsrc x read URL_OR_ID [URL_OR_ID …]`, `rsrc x thread URL_OR_ID`, `rsrc x replies URL_OR_ID`, `rsrc x timeline HANDLE_OR_URL [--backend BACKEND] [--max-requests N]` (profile and newest posts) |
| Reddit | `rsrc reddit search QUERY [--with-comments [N]]`, `rsrc reddit top [SUBREDDIT] [--time day]` (a community's Top tab, default r/popular), `rsrc reddit read URL_OR_ID [--backend ego-browser\|arctic-shift]` |
| Hacker News | `rsrc hn search QUERY`, `rsrc hn read URL_OR_ID [--comments N]` (up to 1000 comments) |
| YouTube | `rsrc youtube search QUERY`, `rsrc youtube read URL_OR_ID` (details and transcript) |
| App Store | `rsrc appstore search NAME [--country CC]`, `rsrc appstore read ID_OR_URL_OR_NAME [--country CC] [--sort helpful] [--limit N] [--max-requests N]` |
| LinkedIn | `rsrc linkedin read URL` (public post and comments), `rsrc linkedin profile URL` (public summary), `rsrc linkedin full URL [--sections experience,education,posts]` (your login, off by default) |
| Instagram | `rsrc instagram search QUERY [--limit 24] [--since YYYY-MM-DD]`, `rsrc instagram read URL [--download DIR] [--comments 20]` |
| TikTok | `rsrc tiktok search QUERY [--limit N] [--since YYYY-MM-DD]`, `rsrc tiktok read URL_OR_ID [--comments N] [--words N]` (details, transcript and top-level comments) |
| RedNote (Xiaohongshu) | `rsrc rednote search QUERY [--sort general\|latest\|likes\|comments\|saves] [--limit N] [--since YYYY-MM-DD]`, `rsrc rednote read URL [--comments N]` |
| All | `rsrc check [CHANNEL…] [--live-x] [--live-reddit]` |

## What each source needs

| Channel | Needs |
|---|---|
| `x` | Nothing for public reads. Search with Ego Lite, a cookie pair, or Google Chrome (`rsrc x connect`, experimental) while public search is unavailable |
| `hn` | Nothing |
| `youtube` | `yt-dlp`, installed with its `yt-dlp-ejs` scripts (Homebrew's `yt-dlp` has them). `youtube read` and `check youtube` also need `deno` 2.3.0 or newer |
| `appstore` | Nothing. Apple's public storefront review feed can lag by a day or two |
| `linkedin` | Nothing. `linkedin full` needs Ego Lite, signed in to LinkedIn, and `RSRC_LINKEDIN_LOGIN=1` |
| `instagram` | [Ego Lite](https://lite.ego.app/) running with `ego-browser` on PATH, signed in to Instagram for search, counts and comments. `--download` also needs `curl` |
| `tiktok` | [Ego Lite](https://lite.ego.app/) running with `ego-browser` on PATH, signed in to TikTok |
| `rednote` | [Ego Lite](https://lite.ego.app/) running with `ego-browser` on PATH, signed in at rednote.com |
| `reddit` | For search, share links and live thread reads: [Ego Lite](https://lite.ego.app/) running, with its `ego-browser` command on your `PATH`, or Google Chrome after `rsrc reddit connect` (the `reddit-chrome` backend, experimental, which also runs on Linux, where Ego Lite does not). Without either, `reddit read` uses the Arctic Shift archive and needs nothing |

On a Mac with Homebrew: `brew install yt-dlp deno`.

Optional: [`vidscribe`](https://github.com/SamuelZ12/vidscribe) (Apple Silicon) and `ffmpeg`. The skill uses them to read the videos and GIFs attached to X posts, and `youtube read` tries `vidscribe` on a short video that has no captions at all. That fallback is experimental: it has not been tested live, and it works only once vidscribe's Qwen3-ASR model is downloaded, since `rsrc` runs it offline.

## `check`

`rsrc check hn appstore` makes one request to each of the two channels. Read `meta.sources` for each outcome, even on exit 0.

A bare `rsrc check` probes the default channels: a public LinkedIn post, HN's front page, Apple's app catalog, and YouTube metadata through `yt-dlp`. It checks X configuration and the local Ego Lite connection without visiting X or Reddit; without Ego Lite, it checks the saved Chrome connection locally, or with neither reads one archived Reddit thread from Arctic Shift. `--live-x` adds a public post read and, if configured in the search order, a FxTwitter search. `--live-reddit` adds one Reddit search page in Ego Lite or the configured Chrome.

## X

FxTwitter's search has failed since 2026-11-19, and FxTwitter's API specification lists it as "Search posts (unavailable)". Until it returns, `rsrc x search` fails with `upstream_error` unless you search with your own X session. [X with your own session](x-session.md) has the setup. `rsrc x read`, `rsrc x thread`, `rsrc x replies` and `rsrc x timeline` work without a login.

`rsrc x read` accepts a numeric post ID or a status or article URL on x.com or twitter.com. Article URLs use `x.com/HANDLE/article/POST_ID`. When FxTwitter supplies an article, either URL returns the article title and its body as Markdown, with links, images and embedded posts in place. For an `x.com/i/article/ARTICLE_ID` link, pass the post that links to the article instead.

`rsrc x thread` takes a status URL or post ID and returns the author's self-thread in order, starting with the first post. FxTwitter can return only part of a long thread. [X reference](../skills/research-sources/references/x.md#one-self-thread) explains how to check for more posts.

On X search, `--limit` caps unique posts across all windows and `--per-window` caps each window (defaults to the total limit if given, otherwise 20). Timeline follows the search order with a shared budget of one to five requests (at least three for a browser timeline). If a later page fails, the posts already read stay in `items` beside the error. With no explicit backend, a single route that fails setup before sending a request can fall back to FxTwitter. Signed-in records expand links where X supplies the destination. A confirmed missing post returns `not_found`, with the reason when available.

## Reddit

Reddit uses your Reddit account when Ego Lite is signed in. Keep account volume low.

A share link costs one plain HTTP request to reddit.com outside the browser, without cookies.

Reddit returns `not_found` for a missing thread or a private, banned or premium community, and `blocked` for a login wall. A removed post may still return its record and a removal notice in `meta.notes`.

`rsrc reddit top` loads a community's Top tab (`/r/SUBREDDIT/top/?t=TIME`, default r/popular for the past day) and scrolls it, up to four times, until it has `--limit` posts. It returns each post's title, author, time, score and comment count, without bodies. In a named community, posts whose permalink names another community go to `meta.rejected`.

Add `--with-comments` after a search query for up to three readable top-level comments in Reddit's Best order on each of the first three threads. Pinned comments are skipped there and reported in `meta.notes`; `reddit read` keeps them with `raw.pinned: true`. Pass `--with-comments 5` for five threads, the maximum. The selected threads load concurrently in one Ego task space, one extra page load each. For short groups, `meta.notes` distinguishes a complete thread from a 15-second wait that expired.

`rsrc reddit read` uses Ego Lite when `ego-browser` is on your `PATH`, and the [Arctic Shift](https://github.com/ArthurHeitmann/arctic_shift) archive otherwise or with `--backend arctic-shift`. An archive thread read sends up to two requests to `arctic-shift.photon-reddit.com` and none to Reddit. It returns the post, then up to 200 archived comments ranked by archived score. Scores and comment counts are the archive's snapshot; `meta.notes` gives the capture time and how many comments the archive supplied. Content the archive marks deleted or removed is shown as a placeholder. On both routes, post and comment text is Markdown with link and image addresses, and a post's gallery images, image, video or link address comes first. Search and `/s/` share links need Ego Lite. The archive sets its rate limits by load and makes no uptime promise.

A comment permalink makes `reddit read` return the post and the linked comment first. Ego Lite includes ancestors and replies shown on the permalink page. Arctic Shift includes archived replies and can spend one extra request checking an empty branch. The linked comment has `raw.linked: true` and is included even with `--comments 0`.

### Reddit through Google Chrome (experimental)

`rsrc reddit connect` opens the dedicated rsrc Chrome profile (the one `rsrc x connect` uses) at Reddit's login page. Sign in there once. Search and live reads then use that window when Ego Lite is not installed, or with `--backend reddit-chrome`. The setting is saved in `reddit-chrome.json` beside the X env file, apart from `x-chrome.json`, so connecting Reddit never changes X search and `rsrc x connect` never changes Reddit. `--cdp ENDPOINT` connects to a Chrome you already run. Reddit shows a logged-out or headless browser a "Prove your humanity" page, which `rsrc` reports as `blocked`; open the URL in the rsrc Chrome profile, complete the check, then rerun once. `--with-comments` threads load one after another, not in parallel.

## YouTube

A `youtube read` transcript comes in lines of about 20 seconds, each led by its start time. YouTube search dates are approximate calendar dates inferred from the age shown in results, or null if unavailable. When results arrive without channel names, search looks each one up through YouTube's public oEmbed endpoint and reports recovered and unavailable names in `meta.notes`.

A video read selects original-language captions, uploaded ones before machine ones. When only another regional variant is uploaded, it is not used and `meta.notes` says so. It may fall back to a second yt-dlp run for captions. A rate limit or bot check stops the read.

## App Store

Read an iOS or Mac app by ID or URL to get the listing followed by written reviews, newest first by default (30). A URL selects its storefront unless you override it. An ambiguous name returns candidate apps and `usage`; rerun with an ID. Ratings are in `engagement.rating`. A review's version is null when Apple leaves it blank or supplies no version. Neither feed promises stability or complete coverage. Use the reviews as dated examples; their frequency and timing cannot establish prevalence or support real-time monitoring.

## Instagram

`rsrc instagram search QUERY` returns up to 48 posts and reels with dates and counts. `rsrc instagram read URL` reads a public post, resolves its media through FastDL and tries to add counts and 20 top-level comments. Search and comments use the Instagram account signed in to Ego Lite. Use `--comments 0` for a public read without that login. A `/share/` link returns `usage`: pass the post URL it opens.

Use `--download DIR` to save the expiring links in `raw.media` as local files. Run `rsrc check instagram` to test the public read and login. See the [Instagram limits and errors](../skills/research-sources/references/instagram.md).

## TikTok

`rsrc tiktok search QUERY` returns the videos on the Videos tab of TikTok's search, ads dropped, up to 36. `rsrc tiktok read URL_OR_ID` returns one video with its transcript in `raw.transcript`, then its top-level comments. Both act as the TikTok account signed in to Ego Lite, in a temporary task space, and wait at least 1.5 seconds between requests. TikTok's terms forbid automated collection, so keep volume low. The caption file comes from TikTok's file server in one request with no cookies. A short link returns `usage`. See the limits and error behavior in the [TikTok reference](../skills/research-sources/references/tiktok.md). Run `rsrc check tiktok` to check the login.

## RedNote (Xiaohongshu)

`rsrc rednote search QUERY` returns up to 40 notes without body text. Pass a full result URL, including `xsec_token`, to `rsrc rednote read URL` for the original note, image links, available translation and up to 50 comments with inline replies. It does not read text in images or return video files or speech. Run `rsrc check rednote` by name to check the login. Use a side account. RedNote can warn or ban it even for reads. Mainland sessions on xiaohongshu.com are untested. See the [RedNote limits and errors](../skills/research-sources/references/rednote.md).

## LinkedIn

`rsrc linkedin read URL` reads a public LinkedIn post in one HTTPS request. It accepts post permalinks and feed update URLs, requires no setup, sends no cookies and never opens a browser or follows a redirect. It requests the post by the ID in the address, so a permalink with an inexact title part still resolves. LinkedIn's terms restrict automated access.

The first item contains the post text, author, publication timestamp and available engagement counts. Comments from the public page follow it. When LinkedIn reports more comments than it supplies, `meta.notes` gives both counts. Videos can include a transcript and duration in `raw`. A refusal ends the read. `rsrc check linkedin` reads one public post.

`rsrc linkedin full URL` reads a profile as the LinkedIn account signed in to Ego Lite. It returns what the public page hides: the headline, the full About text, each job with its dates, and whether you are connected. `--sections` picks from `experience` (the default), `education` and `posts`. The profile is one page load and each section one more, two seconds apart. It only opens pages and scrolls: it cannot connect, follow or message.

It is off by default. LinkedIn forbids automated access and can restrict your account, which is usually your real name and work network. To accept that risk, set `RSRC_LINKEDIN_LOGIN=1` in the environment your agent runs in. A sign-in page, check or limit page ends the read. See the [LinkedIn limits and errors](../skills/research-sources/references/linkedin.md).
