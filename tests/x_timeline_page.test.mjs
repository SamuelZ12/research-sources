import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../src/rsrc/channels/x/timeline_page.js", import.meta.url), "utf8")
  .replace("/* PROJECT_TWEET */", readFileSync(new URL("../src/rsrc/channels/x/project_tweet.js", import.meta.url), "utf8"));
const ops = JSON.parse(readFileSync(new URL("../src/rsrc/channels/x/timeline_ops.json", import.meta.url), "utf8"));

async function lookup(body, handle = "nobody") {
  const bodies = Array.isArray(body) ? [...body] : [body];
  const read = runInNewContext(`(${source})`, {
    performance: { getEntriesByType: () => [{ responseStatus: 200 }] },
    location: { origin: "https://x.com", href: "https://x.com/robots.txt" },
    document: { contentType: "text/plain", querySelector: () => null },
    cookieStore: { get: async () => ({ value: "csrf" }) },
    fetch: async () => ({
      status: 200, ok: true, headers: { get: () => "application/json" }, json: async () => bodies.shift(),
    }),
    URLSearchParams, AbortSignal,
  });
  return read({ handle, limit: 20, maxRequests: 5, application: "token", ops });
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
  const result = await lookup([answer(recorded.UserByScreenName), ...recorded.UserTweets.map(answer)], "aaruHQ");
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
  assert.deepEqual({ ...result }, { error: "upstream_error", requests: 4 });
});
