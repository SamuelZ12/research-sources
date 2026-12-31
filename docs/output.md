# Output reference

Every lookup prints one compact JSON object on stdout, on success and on failure. The example below adds line breaks for readability.

With no arguments, `rsrc` prints a separate JSON object with `bin`, `description`, `version`, `commands`, `on_path` and `help`. It exits 0 without probing sites or checking for updates. A tool on `PATH` does not prove a working session. Use `rsrc check <channel>` for a probe. `--help` prints text with examples. `-v`, `-V` and `--version` print the bare version.

```jsonc
{
  "ok": true,
  "channel": "x",
  "action": "read",
  "input": {"posts": ["https://x.com/karpathy/status/1886192184808149383"]},
  "backend": "fxtwitter",
  "items": [
    {
      "id": "1886192184808149383",
      "url": "https://x.com/karpathy/status/1886192184808149383",
      "title": null,
      "author": "karpathy",
      "published_at": "2025-02-02T23:17:15Z",
      "text": "There's a new kind of coding I call \"vibe coding\", where…",
      "source": "fxtwitter",
      "engagement": {"likes": 38005, "reposts": 3837, "replies": 1501, "quotes": 2702, "views": 8305723},
      "raw": { /* the backend's own record */ }
    }
  ],
  "meta": {
    "returned": 1,             // number of items, including any partial results
    "attempts": [{"backend": "fxtwitter", "outcome": "ok", "requests": 1, "ms": 193}],
    "sources": {},             // `check` only: one outcome per source
    "rejected": [],            // items dropped as a block page or the wrong post
    "failed": [],              // inputs of a multi-input command that could not be read
    "truncated": null,         // "request_cap" when a request limit stopped the command early
    "notes": []                // remarks from the source, and the update notice below
  },
  "error": null                // or {"code": "…", "message": "…"}
}
```

When `x search` or `x timeline` reports `meta.truncated: "request_cap"`, a `warning` appears before `items`. The same line goes to stderr, so it remains visible with `| jq` or `> results.json`. For example: `Partial X search: returned 6 posts (limit 42); request cap reached.` Use `meta.truncated == "request_cap"` in scripts. The warning does not change the exit code. A capped result with zero posts does not establish that no posts matched.

When PyPI has a newer release than the one running, `meta.notes` gains a line such as `rsrc 0.3.0 is out and this is 0.2.0. To update, run: uv tool upgrade research-sources`. `rsrc` asks PyPI at most once a day and keeps the answer in `~/.cache/rsrc/update.json`. A check that fails adds nothing and changes no result. Set `RSRC_NO_UPDATE_CHECK=1` to turn it off.

## Choose the item fields

By default every item has the same nine fields. Unavailable fields are `null`. On lookups and `check`, choose at most one of these options after the command:

- `rsrc hn search python --fields id,title,url` returns only the named item fields. Names come from the nine keys above. Requested text is not shortened. Unknown fields fail before a request.
- `rsrc hn search python --brief` drops null item fields, `source` and most of `raw`. It drops a title identical to the item text. It keeps item kinds, thread context, HN search links, quoted posts, who reposted a post, LinkedIn profile details, RedNote's inline replies and transcript status or text when available. In this view, Reddit comment links use `raw.parent_id`, `raw.post_id` and `raw.depth`. LinkedIn video transcripts use `raw.transcript.text`. It shows the first 1,000 characters of each item, quote or transcript text. Only a shortened text has a sibling `text_chars` with its size before the preview. Omit `--brief` to remove that cut. Source limits such as `--words` still apply.

Both options leave errors, warnings, request limits and exit codes intact. Keep the default for media, nested source data and scripts that expect the full schema.

## Counts and next steps

- `meta.returned` counts entries in `items`, not all matches. This includes parent posts, comments, account rows and candidates. A successful search with zero returned and no truncation found nothing in the requested scope. Never infer a global zero from a request cap, a failed request or an upstream filter.
- HN search reports `meta.matches` if Algolia marks its count exhaustive, otherwise `meta.estimated_matches` if it gives a count. HN reads report `meta.readable_comments` in the fetched tree. App Store reads report `meta.storefront_review_count` only if Apple supplied that count. No extra requests fetch counts.
- `meta.help`, when present, lists command templates or hints. Substitute a returned ID or URL for a placeholder. A usage error includes the relevant command syntax. Spell out long flags. Abbreviations such as `--lim` fail before a request.

## Exit codes

| Exit | Meaning | `error.code` |
|---|---|---|
| `0` | No error, at least one item | none |
| `66` | No error, zero items | none |
| `2` | Bad arguments or setup | `usage`, `config` |
| `1` | Runtime failure. Items read so far stay in `items` | `auth_failed`, `rate_limited`, `blocked`, `url_mismatch`, `not_found`, `upstream_error`, `network_error`, `timeout` |
