# TikTok

`tiktok` reads TikTok through the TikTok account signed in to your own Ego Lite browser. Each command opens one tiktok.com page in a temporary Ego task space and closes it at the end. TikTok's terms forbid automated collection, and TikTok sees these requests as that account. Keep volume low: per question, at most 2 searches and 5 video reads. Stop TikTok on `blocked`, `rate_limited` or `auth_failed` (how long: "Errors on TikTok").

## Search

`rsrc tiktok search QUERY [--limit 12] [--since YYYY-MM-DD]` returns what the Videos tab of TikTok's search shows, in TikTok's order.

- Each item is one video (`raw.kind: video`): its URL, the author's handle, the publish time, the caption in `text`, and views, likes, comments, shares and saves in `engagement`.
- `raw` has the author's display name (`nickname`), `verified`, `duration` in seconds, the caption's `language`, and `captions`, which says whether the video has a caption track.
- Ads are dropped.
- TikTok's web search has no date filter. `--since` drops older videos after they arrive, reads on past them within the page limit, and `meta.notes` says how many. Fewer than `--limit` can remain. `meta.truncated` is `request_cap` if TikTok still had more.
- Search returns no transcripts or comments. Use `tiktok read` on the videos you choose.

## Read

`rsrc tiktok read URL_OR_ID [--comments 20] [--words 5000]` takes a `tiktok.com/@user/video/ID` URL, with or without its query string, or the numeric video ID.

- A short link (`vm.tiktok.com`, `vt.tiktok.com` or `tiktok.com/t/`) returns `usage`. Open it in a browser and pass the full URL it lands on.
- The first item is the video, in the same shape as a search result.
- `raw.transcript` holds the transcript, from TikTok's own caption track: `status`, `source` (`tiktok-asr` for speech recognition), `language`, `words`, `truncated` and `text`. Each line of `text` starts with the time it is spoken. `--words` caps it (default 5000, at most 40000).
- When `raw.transcript.status` is not `ok` or `partial`, there is no transcript. The read still succeeds. `no_captions` means the video has no caption track. `caption_refused` means TikTok's file server refused the caption file. `meta.notes` repeats the status.
- Comments follow the video (`raw.kind: comment`), in TikTok's order. They are top-level comments only, without replies. Each has the commenter's handle, the time, likes, and `raw.reply_count`. TikTok has no link for a comment, so its `url` is the video's.
- `--comments` defaults to 20 and allows 0 to 100. `--comments 0` asks for no comments. When fewer arrive, `meta.notes` says why. A comment that names another video is dropped, and a note counts it.

## Request limits

Every page load, scroll and request in the page waits at least 1.5 seconds after the one before.

- Search loads one search page, checks the login, and scrolls up to twice for more results. A scroll that loads nothing gets one more paced try. That is at most 3 result pages.
- Read loads the video's page, which holds its details, checks the login, then asks for one comment page per 20 comments, plus one. That is at most 6 comment pages. It then makes one request to TikTok's file server for the caption file.
- A block or rate limit stops the command at once.

`rsrc check tiktok` loads the Explore page once and checks that Ego Lite is signed in to TikTok.

## Errors on TikTok

- `auth_failed`: TikTok answered that Ego Lite is not signed in to TikTok. Ask the user to sign in to TikTok in Ego Lite. Stop TikTok until they say it is done.
- `blocked`: TikTok showed a captcha or verification page, or refused the request. Stop TikTok for the session.
- `rate_limited`: stop TikTok for the session. Never retry.
- `config` saying `ego-browser not found`: ask the user to install and open Ego Lite.
- `upstream_error` naming an empty answer or details TikTok kept back: TikTok turned the request down without saying so. Report it and do not rerun. Comments that did arrive stay in `items`; without details there is no transcript.
- `upstream_error` whose message says `shape rsrc does not recognize` or `the page may have changed` will not fix itself. Report it and do not rerun.
