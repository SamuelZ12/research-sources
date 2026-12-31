# X

`x read`, `x thread`, `x replies` and `x timeline` work without a login. `x search` needs the user's own X session while FxTwitter's public search is down.

X posts identify their source as `fxtwitter`, `x-graphql`, `x-browser`, `x-chrome` or `syndication`. Signed-in results expand links when X provides a destination. Syndication reads expose only likes, and they cut long posts short: then `raw.text_truncated` is true and `meta.notes` says so. Say so when you quote one, or rerun later for the full text. When both public sources confirm a missing post, the read returns `not_found`. An ID dated more than a day in the future returns `not_found` without a request.

## One post or article

For an article, use `x.com/HANDLE/article/POST_ID` as the URL. If you have an `x.com/i/article/ARTICLE_ID` link, pass the post that links to the article instead.

For a post with an article from FxTwitter, `title` and `text` contain the article title and body as Markdown: headings, lists, quotes, code fences, bold and italic, links in place as `[text](URL)`, the cover and inline images as `![image](URL)`, and embedded posts as `[post: URL]`. `raw.article.links` and `raw.article.images` list the addresses. An embed FxTwitter does not resolve shows as a marker such as `[image]`. The item ID and URL identify the publishing post, and `raw.text` keeps the post text. When the source supplies a poll, `text` adds its choices and reported vote counts or percentages. `raw.text` has the post text without the result, and `raw.poll` holds the poll separately. Supplied polls on quoted posts are in `raw.quoted.poll`. The syndication fallback can report counts without percentages. For ordinary posts, `text` contains the post text.

The post's photos, videos and GIFs are in `raw.media`, with `type`, `url` and `duration` in seconds. A quoted post's media are in `raw.quoted.media`. Open every entry before you explain, summarize or quote a post.

- `photo`: download it and view it.
- `video`: if `vidscribe` is installed (optional, Apple Silicon only), run `vidscribe URL` and read the transcript. Then view frames from the video file whose path it prints (`ffmpeg -i FILE -vf fps=1/5 f%02d.jpg`).
- `gif`, or a video that vidscribe rejects for having no sound: download it and view frames from it with the same `ffmpeg` command.

Done when every entry is opened, or named in your answer as unopened with the reason.

`x search`, `x thread`, `x replies` and `x timeline` items carry the same `raw.media`.

## One self-thread

`rsrc x thread URL_OR_ID` takes the status URL or ID of any post in a self-thread. FxTwitter returns the author's posts starting with the first one, in the same item format as `x read`. A standalone post returns one item with a note in `meta.notes`. When FxTwitter has no thread for the ID, the command spends up to four more requests, the ones `x read` makes, to tell a missing post (`not_found`) from a FxTwitter failure (`upstream_error`).

If the post replies to another account, or its self-thread starts with such a reply, `x thread` returns the author's posts from that reply on. A note gives the parent post's author and URL, or says FxTwitter could not show it (deleted or protected).

FxTwitter can cut long threads short without warning. `meta.notes` gives the number returned and flags a likely cut when first lines carry consistent counters like `(1/6)` that indicate more posts. To check for more, run `rsrc x replies LAST_POST_ID --rank recency` on the last returned post and look for replies by the same author.

## One account

`x timeline` takes a handle, `@handle` or an x.com account URL. It returns the account first, then its timeline: posts, reposts and its replies to itself, newest first.

- On the account item, `title` is the display name, `text` the bio and `published_at` the join date.
- A repost sits where the account reposted it and keeps the original post's date. Its `author` is the account that wrote it, and the reposting handle is in `raw.reposted_by`.
- When `meta.notes` says none of the posts is by the handle, there is no account item.

Timeline follows the search order below. Without an explicit backend, a single route that fails setup before making a request can fall back to FxTwitter. Override the route with `--backend`, or set `--max-requests` (1 to 5, including the account lookup). The browser timeline needs at least three requests (navigation, account lookup, feed); fewer fails setup (`config`). `--limit` counts posts, up to 200. Check `meta.truncated`. When a later page fails, `error` is set and `items` keeps what was read.

For posts on one topic, replies to others or a date range, use `rsrc x search 'from:HANDLE …' --since YYYY-MM-DD`.

FxTwitter's timeline also answers 404 for real accounts. Its `upstream_error` cannot establish that the account is missing.

## Which backend answers a search

Read `backend`, `meta.attempts` and `meta.notes` to see what answered or failed.

If `x search` or `x timeline` stops at its request cap, the CLI puts a `warning` before `items` and prints it on stderr. Report that the results are partial and give the returned post count, even if `ok` is true.

- With a Chrome connection, `x search` and `x timeline` use `x-chrome`.
- Without a Chrome connection or a search order, a configured cookie pair selects `x-graphql`. With neither cookie, search uses public `fxtwitter`. A partial pair is `config`.
- When public search fails with `upstream_error` or `network_error` and the user has X signed in to Ego Lite, use `rsrc x search --backend x-browser "Claude Code" --limit 10`. It searches inside that browser without exporting cookies. It needs at least two requests and runs one browser X command at a time. `RSRC_X_SEARCH=x-browser` makes it the default. Select it alone.
- Otherwise `RSRC_X_SEARCH` can order FxTwitter and x-graphql. Only upstream and network errors permit fallback, within the shared request cap.

The Google Chrome route is experimental, because X can refuse a first sign-in in the dedicated window. Suggest it only when the user has no Ego Lite and no cookie pair. To set it up, the user runs `rsrc x connect` and signs in to X in the dedicated window. `rsrc x search` and `rsrc x timeline` then reopen the dedicated browser if needed. For an existing debugging Chrome, the user connects with `rsrc x connect --cdp http://127.0.0.1:PORT`. `rsrc check x` checks the local endpoint without trying an X login.

Stop on authentication errors, verification pages and rate limits. If X hands a verification page to the user, pass on the message.

## Sentiment loop

Keep signed-in volume low. Per question, use one windowed Latest search and at most one Top pass (default 25 requests each).

1. **Search the whole period in windows.** Use `--limit N` for a total across windows. Each window defaults to that limit, or 20 without it. Set a smaller `--per-window` to sample more windows. On success with fewer than N posts, check `meta.notes` for the reason.
   ```
   rsrc x search '"Claude Code" Codex -filter:replies lang:en' --since 2026-10-06 --per-window 20
   ```
   `--since` splits the range into 7-day windows (`--window-days`), newest first, ending today unless `--until` is given. With many windows on signed-in X, add `--wait` and a command timeout over an hour, and do other work meanwhile: if the account's budget runs low, the search waits for the reset and finishes. When Latest is thin or noisy, run one `--top` pass with the same query and the same `--since` and `--until`. It is a separate command with its own `--max-requests` budget, and it returns higher-engagement posts.
2. **Sort the signal.** A post is an opinion only when it states a view or an experience. Announcements, release bots, link roundups, giveaways and bare "which is better?" questions are context.
3. **Expand the conversations that matter.** `x replies` returns direct replies and their reply chains in FxTwitter's order, ranked by likes (`--rank recency` for newest). Each reply counts toward `--limit`. A direct reply has the requested post ID in `raw.reply_to_id`. A reply to a reply has its parent's ID there. FxTwitter can stop sending replies well short of the post's reply count, most often with `--rank recency`; `meta.notes` then gives both numbers. Treat the replies as a sample, not the whole conversation, and try `--rank likes` for more.
4. **Quote from tool output only.**

Done when every claim traces to a post URL from `items`, and each window searched is represented or noted as empty.

Query operators pass through to X: `"exact phrase"`, `from:`, `to:`, `@handle`, `filter:replies`, `-filter:replies`, `min_faves:10`, `min_replies:5`, `min_retweets:5`, `lang:en`, `url:github.com`, `A OR B`, `-word`, `filter:media`, `filter:links`, `filter:has_engagement` (at least one like, reply or repost).

Operators that answer a question no other command does:

| Question | Query |
| --- | --- |
| Who quoted this post? | `quoted_tweet_id:<post ID>` |
| Every reply in a conversation, newest first | `conversation_id:<ID of its first post>` |
| An account's own threads | `from:<handle> filter:self_threads` |
| Quote posts about a topic | `<words> filter:quote` |
| Posts by members of a public List | `list:<List ID>` |

Give dates only through `--since` and `--until` (YYYY-MM-DD, UTC). `--until` is exclusive, so `--until 2026-11-01` covers October 31.

## Errors on X

- `rate_limited` on signed-in X: with `meta.retry_at`, never retry or route around that command (search or timeline) before that time. You may rerun after it, and the other command may still run. Only when the message offers `--wait`, or the items were cut short by the reserve, may you rerun now with `--wait` and a command timeout over an hour: it waits for the reset, then finishes. Without `retry_at`, stop both for the session.
- `auth_failed`: for `x-graphql`, ask the user to refresh the cookie pair. For `x-browser`, ask the user to check the signed-in X session in Ego Lite. For `x-chrome`, ask the user to check it in the connected Chrome profile.
- `upstream_error` or `network_error` on `x search`: after the one rerun, try the other backend with `--backend` only if it is absent from `meta.attempts`. If every SearchTimeline query ID was rejected, stop using that backend and pass the user the printed fix.
- `config` that says another browser X command is running: wait for it to finish and rerun.
