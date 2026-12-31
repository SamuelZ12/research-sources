import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const script = name => readFileSync(new URL(`../src/rsrc/channels/x/${name}`, import.meta.url), "utf8");
const ops = JSON.parse(script("timeline_ops.json"));

async function lookup(body, handle = "nobody", responses = [], page = "timeline_page.js", resume = undefined, urls = []) {
  const source = script(page).replace("/* PROJECT_TWEET */", script("project_tweet.js"))
    .replace("/* RATE */", script("rate.js"));
  const bodies = Array.isArray(body) ? [...body] : [body];
  const read = runInNewContext(`(${source})`, {
    performance: { getEntriesByType: () => [{ responseStatus: 200 }] },
    location: { origin: "https://x.com", href: "https://x.com/robots.txt" },
    document: { contentType: "text/plain", querySelector: () => null },
    cookieStore: { get: async () => ({ value: "csrf" }) },
    fetch: async url => {
      urls.push(url);
      const {status = 200, remaining = null, reset = null, type = "basic", refuse, cut} = responses.shift() || {};
      if (refuse) throw refuse;
      const headers = new Headers({"content-type": "application/json"});
      if (remaining !== null) headers.set("x-rate-limit-remaining", remaining);
      if (reset !== null) headers.set("x-rate-limit-reset", reset);
      return {type, status, ok: status === 200, headers, json: async () => { if (cut) throw cut; return bodies.shift(); }};
    },
    URLSearchParams, AbortSignal,
  });
  return read({ handle, reserve: 5, limit: 20, maxRequests: 5, application: "token", ops, resume });
}

test("search returns the SearchTimeline budget, not zero for absent headers", async () => {
  const doc = JSON.parse(readFileSync(new URL("fixtures/x_graphql_latest.json", import.meta.url), "utf8"));
  const rate = {remaining: 49, reset: 1797800000};
  const result = await lookup(doc, null, [rate], "browser_page.js");
  assert.ok(result.tweets.length);
  assert.deepEqual({...result.rate}, rate);
  const missing = await lookup(doc, null, [{reset: "unknown"}], "browser_page.js");
  assert.deepEqual({...missing.rate}, {remaining: null, reset: null});
});

for (const status of [429, 200]) {
  test(`search and timeline return the limiting response's reset (HTTP ${status})`, async () => {
    const error = {errors: [{code: 88}]};
    const limited = {status, remaining: 0, reset: 1797800000};
    const user = {data: {user: {result: {rest_id: "123", core: {screen_name: "nobody"}}}}};
    const search = await lookup(error, null, [limited], "browser_page.js");
    const timeline = await lookup([user, error], "nobody", [{remaining: 10, reset: 1797800100}, limited]);
    for (const result of [search, timeline]) {
      assert.equal(result.error, "rate_limited");
      assert.deepEqual({...result.rate}, {remaining: 0, reset: 1797800000});
    }
  });
}

test("X's answers for a missing or suspended account are not_found", async () => {
  // Live UserByScreenName answers, 2026-12-08.
  assert.deepEqual({ ...await lookup({ data: {} }) }, { error: "not_found", reason: "no_account", requests: 2 });
  const suspended = { __typename: "UserUnavailable", message: "User is suspended", reason: "Suspended" };
  assert.deepEqual({ ...await lookup({ data: { user: { result: suspended } } }) },
                   { error: "not_found", reason: "suspended", requests: 2 });
  assert.deepEqual({ ...await lookup({ data: [] }) }, { error: "upstream_error", requests: 2 });
});

test("an empty last page that repeats the bottom cursor ends the timeline", async () => {
  // Live answers for @aaruHQ, 2026-12-09, trimmed: the second UserTweets page holds only the two
  // cursors, and its bottom cursor is the one the first page gave.
  const recorded = JSON.parse(readFileSync(new URL("fixtures/x_user_tweets_end.json", import.meta.url), "utf8"));
  const answer = result => ({ data: { user: { result } } });
  const lowest = {remaining: 8, reset: 1797800000};
  const result = await lookup([answer(recorded.UserByScreenName), ...recorded.UserTweets.map(answer)], "aaruHQ",
                              [{remaining: 15}, lowest, {remaining: 10, reset: 1797800100}]);
  assert.deepEqual({...result.rate}, lowest);
  assert.equal(result.error, undefined);
  assert.notEqual(result.capped, true);
  assert.equal(result.requests, 4);
  assert.equal(result.account.core.screen_name, "aaruHQ");
  assert.deepEqual([...result.tweets].map(t => t.tweet.rest_id),
                   ["2118772342079795332", "2105295849748107567", "2103151735271231762", "2103151766451999209"]);
});

test("a replayed page that repeats the bottom cursor is still an error", async () => {
  const recorded = JSON.parse(readFileSync(new URL("fixtures/x_user_tweets_end.json", import.meta.url), "utf8"));
  const answer = result => ({ data: { user: { result } } });
  const first = answer(recorded.UserTweets[0]);
  const result = await lookup([answer(recorded.UserByScreenName), first, first], "aaruHQ");
  assert.equal(result.error, "upstream_error");
  assert.equal(result.requests, 4);
  assert.equal(result.tweets.length, 4);
});

test("a timeline keeps the last successful page without spending the reserve", async () => {
  const recorded = JSON.parse(readFileSync(new URL("fixtures/x_user_tweets_end.json", import.meta.url), "utf8"));
  const answer = result => ({ data: { user: { result } } });
  const low = {remaining: 5, reset: Math.floor(Date.now() / 1000) + 600};
  const result = await lookup([answer(recorded.UserByScreenName), answer(recorded.UserTweets[0])], "aaruHQ",
                              [{remaining: 30}, low]);
  assert.deepEqual({...result.rate}, low);
  assert.equal(result.requests, 3);
  assert.equal(result.truncated, "rate_limited");
  assert.equal(result.tweets.length, 4);
});

test("a low lookup budget stops before UserTweets, even without a usable reset", async () => {
  const recorded = JSON.parse(readFileSync(new URL("fixtures/x_user_tweets_end.json", import.meta.url), "utf8"));
  for (const reset of [null, 1, Math.floor(Date.now() / 1000) + 600]) {
    const rate = {remaining: 5, reset};
    const result = await lookup({data: {user: {result: recorded.UserByScreenName}}}, "aaruHQ", [rate]);
    assert.deepEqual({...result.rate}, rate);
    assert.equal(result.requests, 2);
    assert.equal(result.truncated, "rate_limited");
    assert.equal(result.account.core.screen_name, "aaruHQ");
    assert.equal(result.tweets.length, 0);
  }
});

test("a timeline cut short resumes at its cursor without a second lookup", async () => {
  const user = {data: {user: {result: {rest_id: "123", core: {screen_name: "nobody"}, legacy: {statuses_count: 2}}}}};
  const page = (id, cursor) => ({data: {user: {result: {timeline: {timeline: {instructions: [{
    type: "TimelineAddEntries", entries: [
      {content: {itemContent: {tweet_results: {result: {rest_id: id, legacy: {full_text: "post " + id},
        core: {user_results: {result: {core: {screen_name: "nobody"}}}}}}}}},
      ...(cursor ? [{content: {cursorType: "Bottom", value: cursor}}] : [])]}]}}}}}});
  const cut = await lookup([user, page("1", "next")], "nobody", [{remaining: 40}, {remaining: 5}]);
  assert.equal(cut.truncated, "rate_limited");
  assert.equal(cut.cursor, "next");
  const resume = JSON.parse(JSON.stringify({account: cut.account, tweets: cut.tweets, cursor: cut.cursor}));
  const urls = [];
  const done = await lookup([page("2")], "nobody", [{remaining: 40}], "timeline_page.js", resume, urls);
  assert.equal(done.error, undefined);
  assert.deepEqual([...done.tweets].map(entry => entry.tweet.rest_id), ["1", "2"]);
  assert.equal(done.requests, 2);
  assert.equal(JSON.parse(new URL(urls[0], "https://x.com").searchParams.get("variables")).cursor, "next");
});

test("a timeline returns the posts it read before a later answer failed", async () => {
  const recorded = JSON.parse(readFileSync(new URL("fixtures/x_user_tweets_end.json", import.meta.url), "utf8"));
  const answer = result => ({ data: { user: { result } } });
  for (const [failure, code] of [[{status: 500}, "upstream_error"], [{status: 429}, "rate_limited"],
                                 [{refuse: new TypeError("Failed to fetch")}, "network_error"]]) {
    const result = await lookup([answer(recorded.UserByScreenName), answer(recorded.UserTweets[0])], "aaruHQ",
                                [{}, {}, failure]);
    assert.equal(result.error, code);
    assert.equal(result.requests, 4);
    assert.equal(result.account.core.screen_name, "aaruHQ");
    assert.equal(result.tweets.length, 4);
  }
});

for (const [what, answer, code] of [
  ["a lost connection", {refuse: new TypeError("Failed to fetch")}, "network_error"],
  ["a body cut short", {cut: new TypeError("network error")}, "network_error"],
  ["a stalled body", {cut: new DOMException("signal timed out", "TimeoutError")}, "timeout"],
  ["a body that is not JSON", {cut: new SyntaxError("Unexpected end of JSON input")}, "upstream_error"],
  ["a redirect", {type: "opaqueredirect", status: 0}, "blocked"],
]) {
  test(`${what} is ${code} for search and timeline`, async () => {
    for (const page of ["browser_page.js", "timeline_page.js"])
      assert.equal((await lookup({}, "nobody", [answer], page)).error, code, page);
  });
}

test("search reads X's end marker and posts added to a module", async () => {
  const doc = instructions => ({data: {search_by_raw_query: {search_timeline: {timeline: {instructions}}}}});
  const item = {itemContent: {tweet_results: {result: {rest_id: "7", legacy: {full_text: "seven"},
    core: {user_results: {result: {core: {screen_name: "alice"}}}}}}}};
  const end = {type: "TimelineTerminateTimeline", direction: "Bottom"};
  const more = {content: {cursorType: "Bottom", value: "next"}};
  const search = instructions => lookup(doc(instructions), null, [], "browser_page.js");
  const last = await search([{type: "TimelineAddEntries", entries: [{content: item}, more]}, end]);
  assert.equal(last.tweets.length, 1);
  assert.equal(last.cursor, null);
  const empty = await search([end]);
  assert.equal(empty.error, undefined);
  assert.equal(empty.tweets.length, 0);
  const added = await search([{type: "TimelineAddToModule", moduleItems: [{item}]},
                              {type: "TimelineReplaceEntry", entry: more}]);
  assert.deepEqual([...added.tweets].map(tweet => tweet.rest_id), ["7"]);
  assert.equal(added.cursor, "next");
});
