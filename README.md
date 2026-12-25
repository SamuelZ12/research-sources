# research-sources (`rsrc`)

`rsrc` is a command-line tool that lets an AI agent read sites that web search covers poorly: X, Reddit, Hacker News, YouTube and [five more](#sources).

- **Finds what web search misses.** In a five-topic test, an agent with an early `rsrc` cited at least four URLs per topic that web search alone did not.
- **Fast.** Most lookups take under a second. On X and Reddit, `rsrc` was 2 to 12 times faster than Agent-Reach.
- **Honest.** A login wall, a CAPTCHA page or the wrong post is an error, never a result. `rsrc` had no false success in 264 test runs on its six sources.
- **Free.** No API keys. Only X search, Reddit search, Instagram search and comments, TikTok and RedNote need your own session.

The [measurements](docs/comparisons.md) have the method and limits behind each number.

```sh
rsrc x read https://x.com/karpathy/status/1886192184808149383
rsrc hn search "vibe coding" --brief
rsrc youtube read https://youtu.be/7xTGNNLPyMI
```

Each lookup prints one JSON object. Use `--brief` to scan results or `--fields url,title,author` to pick item fields. Omit both for full text and source records. The [output reference](docs/output.md) shows a full example.

## Install

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/). `rsrc` has no other Python dependencies.

```sh
uv tool install research-sources
rsrc check hn appstore
```

The check sends one request to each source and prints the outcome under `meta.sources`.

On Windows, use PowerShell 7 or cmd.exe. Windows PowerShell 5.1 re-encodes a program's output: `> file.json` writes UTF-16, and a pipe adds a byte order mark and turns non-ASCII text into `?`. In 5.1, save a result with `cmd /c "rsrc hn search claude > results.json"`, or run `[Console]::OutputEncoding = [Text.Encoding]::UTF8` once, then `rsrc ... | Out-File -Encoding utf8 results.json`, and read that file as `utf-8-sig`.

Sites change, so update now and then with `uv tool upgrade research-sources`. Once a day `rsrc` asks PyPI for the newest version, and when yours is older it says so in `meta.notes` with the command to run. `RSRC_NO_UPDATE_CHECK=1` turns that off.

The Ego Lite routes (Reddit, signed-in X, TikTok, RedNote, Instagram) open their pages in Ego Lite's default profile. If you signed in to a site in another profile, set `RSRC_EGO_PROFILE` to that profile's ID (`ego-browser nodejs -e 'console.log(await profiles())'` lists them).

Then give your agent the [skill](skills/research-sources/SKILL.md), which says which command answers which question and what to do on each error:

```sh
npx skills add SamuelZ12/research-sources
```

Claude Code and Codex can also install it as a plugin:

```sh
claude plugin marketplace add SamuelZ12/research-sources && claude plugin install research-sources@research-sources
codex plugin marketplace add SamuelZ12/research-sources && codex plugin add research-sources@research-sources
```

Otherwise, copy the `skills/research-sources` folder into the folder your agent loads skills from. Then ask something like "What is Hacker News saying about Claude Code this month?"

## Sources

| Source | Commands | Extra setup |
|---|---|---|
| X | `x read`, `x thread`, `x replies`, `x timeline`, `x search` | [Your own X session](docs/x-session.md), for `x search` only |
| Reddit | `reddit read`, `reddit search`, `reddit top` | [Ego Lite](https://lite.ego.app/) (macOS, Windows), or Google Chrome on any system including Linux after `rsrc reddit connect` (experimental), for search and live threads. Without either, `reddit read` uses the public [Arctic Shift](https://github.com/ArthurHeitmann/arctic_shift) archive |
| Hacker News | `hn search`, `hn read` | None |
| YouTube | `youtube search`, `youtube read` (details and transcript) | `yt-dlp`, and `deno` for `youtube read` and `check youtube` |
| LinkedIn | `linkedin read` (public post and comments), `linkedin profile` (public profile summary), `linkedin full` (headline, work history, education, posts; off by default) | None. `linkedin full` needs [Ego Lite](https://lite.ego.app/), signed in to LinkedIn, and `RSRC_LINKEDIN_LOGIN=1` |
| Instagram | `instagram search`, `instagram read` (public posts and reels, media, counts and comments) | [Ego Lite](https://lite.ego.app/), signed in to Instagram for search, counts and comments. Downloads need `curl` |
| TikTok | `tiktok search`, `tiktok read` (details, transcript and comments) | [Ego Lite](https://lite.ego.app/), signed in to TikTok |
| RedNote (Xiaohongshu) | `rednote search`, `rednote read` (note, comments and inline replies) | [Ego Lite](https://lite.ego.app/), signed in to RedNote. Use a side account |
| App Store | `appstore search`, `appstore read` (listing and reviews) | None |

Each command starts with `rsrc`, and `--help` lists its flags. On a Mac with Homebrew, `brew install yt-dlp deno` covers YouTube. X, Reddit, Instagram, TikTok, RedNote and `linkedin full` commands can act as your own account, so keep their volume low. The [source reference](docs/sources.md) has the full syntax and what each source returns and omits.

## How it works

`rsrc` has no scraper farm, proxy or API key. Each command either asks a public service or loads a page in your own browser.

| Source | Where the data comes from | Uses your account |
|---|---|---|
| X posts, threads, replies | [FxTwitter](https://github.com/FxEmbed/FxEmbed), a public service that serves X posts as JSON | No |
| X search, X timeline | X itself, as the account signed in to Ego Lite, a cookie pair or Chrome. A timeline falls back to FxTwitter when no session is set up | Yes |
| Reddit search, live threads | reddit.com pages loaded in a background tab of Ego Lite, or of the dedicated rsrc Chrome profile | Yes, if that browser is signed in to Reddit |
| Reddit threads without a browser | The public [Arctic Shift](https://github.com/ArthurHeitmann/arctic_shift) archive. No request goes to Reddit | No |
| Hacker News | The public Algolia HN API | No |
| YouTube | `yt-dlp` on your machine | No |
| LinkedIn posts, public profiles | One HTTPS request for the public page, with no cookies | No |
| LinkedIn full profiles (`linkedin full`) | LinkedIn pages in an Ego Lite task space | Yes, the LinkedIn account signed in to Ego Lite. Off until you set `RSRC_LINKEDIN_LOGIN=1` |
| Instagram public read (`--comments 0`) | Instagram's public post metadata and [FastDL](https://fastdl.app/) in an Ego Lite task space | No Instagram account |
| Instagram search, counts and comments | Instagram pages in Ego Lite | Yes, the Instagram account signed in to Ego Lite |
| TikTok | tiktok.com pages loaded in an Ego Lite task space, and TikTok's file server for captions | Yes, the TikTok account signed in to Ego Lite |
| RedNote | Explore in an Ego Lite task space | Yes, the RedNote account signed in to Ego Lite |
| App Store | Apple's public storefront and review feed | No |

**Can it get my account limited or banned?** Only the rows marked "Yes" touch an account, and there the risk is real: X, Reddit, LinkedIn, Instagram, TikTok and RedNote restrict automated access, and they see those requests as you. `rsrc` keeps the volume small. A search is capped at 25 requests and a timeline at five. On a rate limit, a login wall or a verification page it stops and does not retry or switch routes. A default Instagram read can still return the public post with a note. `linkedin full` is off until you turn it on, because a LinkedIn account is usually your real name and work network, and you can't swap in a side account. If you would rather not take the risk, use only the commands that need no account.

## Output

Run `rsrc` alone to see commands and local tools without contacting any site. Use `rsrc check hn` to test a source. `rsrc --version`, `-v` and `-V` print the version number.

Every lookup prints one JSON object with the same envelope on stdout, on success and on failure. `meta.returned` counts items. `meta.help` gives the valid syntax on usage errors and a read command after searches. Exit `0` means at least one item, and `66` means none. Exit `2` means bad arguments or setup. Exit `1` means a runtime failure with a code such as `rate_limited`, `blocked` or `not_found`. The [output reference](docs/output.md) has the full shape and every error code.

## How it compares

- **Want a finished brief?** Use [last30days](https://github.com/mvanhorn/last30days-skill). It searches many sites, scores the results and writes the report.
- **Need Chinese platforms such as Bilibili and Xiaohongshu?** Use [Agent-Reach](https://github.com/Panniantong/Agent-Reach), which has a longer site list.
- **Already have web search?** Use `rsrc`. It adds each site's own results in one shape and does nothing else.

On 2026-11-25 the three tools ran the same 34 lookups in two sessions about 16 hours apart; 12 of the lookups were on sources `rsrc` has since dropped. On LinkedIn, Agent-Reach reported success on 12 runs that returned a not-found page or a sign-up page. The [full table](docs/comparisons.md#4-rsrc-agent-reach-and-last30days-on-the-same-lookups) has every result, including the four lookups a new `rsrc` install fails without a login.

## Limits

- **Read-only.** `rsrc` never posts, likes, follows or trades.
- **No ranking, merging or caching.** Each list is that site's own results in that site's order, fetched again on every command.
- **Not a web search.** Pair it with one.
- **Only what web search misses.** For GitHub, use the [GitHub CLI](https://cli.github.com/) (`gh`). For other sites, use web search or a page fetch.
- **Unofficial routes.** `rsrc` reads X, Reddit, YouTube, LinkedIn, Instagram, TikTok, RedNote and the App Store without their official APIs. X, Reddit, LinkedIn and TikTok restrict automated access in their terms, and X, Reddit, LinkedIn, Instagram, TikTok or RedNote can limit an account that `rsrc` uses. A route can change or block without notice, and then `rsrc` fails with an error code. You are responsible for following each site's terms.
- **Early software.** One maintainer. Live sources have been tested on macOS only.

## Running agents in the cloud?

`rsrc` reads X and Reddit through the login on your own machine, so it can't run where your agents run in the cloud, such as Claude Code on the web, Codex cloud or a scheduled job on a server. If you need it there, DM me on X at [@samuelxzhang](https://x.com/samuelxzhang) and tell me what your agent does.

## Contributing

[`CONTRIBUTING.md`](CONTRIBUTING.md) has the setup and the rules a change must keep.

## License

[MIT](LICENSE). The request shape for X's web search is ported from @steipete/bird v0.8.0 (MIT, Copyright (c) 2025 Peter Steinberger). bird is no longer published. Its notice is in [`THIRD_PARTY_NOTICES`](THIRD_PARTY_NOTICES).
