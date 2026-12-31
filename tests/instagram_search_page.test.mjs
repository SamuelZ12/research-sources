import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../src/rsrc/channels/instagram_search_page.js", import.meta.url), "utf8");
const fixture = JSON.parse(readFileSync(new URL("./fixtures/instagram.json", import.meta.url)));
const origin = "https://www.instagram.com";
const search = { action: "search", url: origin + "/explore/search/keyword/?q=desk", limit: 48 };

async function run(input, { path = "/", cookie = "ds_user_id=123456", status = 200, results = fixture.search,
  fetch, graphql = 200, query = "", login = false, delays = [], fetchDelay = 0, captchaAfter, secondStatus = graphql, wheelError } = {}) {
  const calls = [], events = [], lines = [];
  let time = 5000, enabled = false, closed = false;
  function serve(id) {
    if (!enabled) return;
    for (const requestId of ["other", id]) {
      const response = { url: origin + "/api/graphql", status: id === "1" ? secondStatus : graphql };
      events.push({ method: "Network.responseReceived", params: { requestId, response } },
        { method: "Network.loadingFinished", params: { requestId } });
    }
  }
  const page = {
    async cdp(method, params) {
      if (method === "Network.enable") enabled = true;
      else {
        assert.equal(method, "Network.getResponseBody");
        const data = results[params.requestId] || { data: { other: true } };
        const body = typeof data === "string" ? data : JSON.stringify(data);
        return { body: Buffer.from(body).toString("base64"), base64Encoded: true };
      }
    },
    events: () => events.splice(0),
    evaluate(fn, arg) {
      if (!arg) time += delays.shift() || 0;
      if (arg === info) time += fetchDelay;
      return fn(arg);
    },
    goto(url) { calls.push([url, time]); serve("0"); },
    mouse: { move() {}, wheel() { calls.push(["wheel", time]); if (wheelError) throw wheelError; serve("1"); } },
  };
  await runInNewContext(`(async () => {${source}\n})()`, {
    INPUT: { ...input, pace_ms: 1500 }, Buffer, URL, URLSearchParams,
    taskSpace: () => ({ page: () => page, finish({ keep }) { closed = keep.length === 0; } }),
    Date: { now: () => time }, setTimeout(fn, ms) { time += ms; fn(); },
    document: { cookie, querySelector: selector => selector.includes('input[type="password"]') ? login : calls.at(-1)?.[0] === captchaAfter },
    location: { origin, pathname: path, search: query },
    performance: { getEntriesByType: () => [{ responseStatus: status }] },
    fetch(url, opts) { calls.push([url, time]); return fetch(url, opts); },
    console: { log: line => lines.push(line) },
  });
  assert.ok(closed);
  assert.equal(lines.length, 1);
  assert.match(lines[0], /^RSRC_INSTAGRAM /);
  assert.doesNotMatch(lines[0], /123456|"viewer"/);
  for (let i = 1; i < calls.length; i++) assert.ok(calls[i][1] - calls[i - 1][1] >= 1500);
  return { out: JSON.parse(lines[0].slice("RSRC_INSTAGRAM ".length)), calls: calls.map(([name]) => name) };
}

test("one wheel for two search answers, ignoring unrelated GraphQL", async () => {
  const { out, calls } = await run(search);
  assert.deepEqual(calls, [search.url, "wheel"]);
  assert.equal(out.search.length, 2);
  assert.equal(out.search[1].body.data.xdt_fbsearch__top_serp_graphql.edges[0].node.items[0].code, "DhBKL64IeCO");
  assert.deepEqual((await run({ ...search, limit: 3 })).calls, [search.url]);
});

test("search scrolls past posts older than since", async () => {
  const since = 1_796_083_200;
  const results = structuredClone(fixture.search);
  const date = (n, taken_at) => {
    for (const item of results[n].data.xdt_fbsearch__top_serp_graphql.edges[0].node.items) item.taken_at = taken_at;
  };
  date(0, since - 1);
  assert.deepEqual((await run({ ...search, limit: 3, since }, { results })).calls, [search.url, "wheel"]);
  date(0, since);
  assert.deepEqual((await run({ ...search, limit: 3, since }, { results })).calls, [search.url]);
});

test("read reports its own page limit, not the end of the comments", async () => {
  let n = 0;
  const pages = endless => ({ fetch(url) {
    const body = url === info ? fixture.info : structuredClone(fixture.comments);
    if (url !== info) {
      body.comments = [{ ...body.comments[0], pk: String(++n) }];
      body.next_min_id = endless ? "cursor" + n : null;
    }
    return { status: 200, url: origin + url, text: () => JSON.stringify(body) };
  } });
  const cut = (await run({ ...read, comments: 100 }, pages(true))).out;
  assert.deepEqual([cut.comments.length, cut.capped], [10, true]);
  assert.ok(!(await run({ ...read, comments: 100 }, pages(false))).out.capped);
  assert.ok(!(await run({ ...read, comments: 10 }, pages(true))).out.capped);
});

test("redirects, missing viewer and rate limits stop before a wheel", async () => {
  for (const path of ["/auth_platform/recaptcha/", "/challenge/", "/accounts/login/"]) {
    const { out, calls } = await run(search, { path });
    assert.equal(out.path, path);
    assert.deepEqual(calls, [search.url]);
  }
  const results = structuredClone(fixture.search);
  delete results[0].data.xdt_viewer;
  const { out, calls } = await run(search, { results });
  assert.deepEqual(calls, [search.url]);
  assert.equal(out.search[0].body.data.xdt_viewer, null);
  assert.equal((await run(search, { graphql: 429 })).out.search[0].status, 429);
});

const read = { action: "read", pk: "4022572021388276736", comments: 4 };
const info = `/api/v1/media/${read.pk}/info/`;
const comments = `/api/v1/media/${read.pk}/comments/?can_support_threading=true&permalink_enabled=false`;

test("read follows next_min_id even with has_more_comments false, without exposing cursors", async () => {
  const { out, calls } = await run(read, { delays: [0, 500], fetchDelay: 500, fetch(url, options) {
    assert.equal(options.headers["X-IG-App-ID"], "936619743392459");
    assert.equal(options.headers["X-Requested-With"], "XMLHttpRequest");
    const body = url === info ? fixture.info : structuredClone(fixture.comments);
    if (url.includes("min_id=")) body.comments[0].pk = "4";
    return { status: 200, url: origin + url, text: () => JSON.stringify(body) };
  } });
  assert.deepEqual(calls, [origin + "/", info, comments, comments + "&min_id=cursor"]);
  assert.equal(out.comments.length, 2);
  assert.equal(out.comments[0].body.comments[0].pk, "18112104113193710");
  assert.doesNotMatch(JSON.stringify(out), /cursor/);
});

test("no media fetch on sign-out, login check or challenge; no comments after 429", async () => {
  for (const options of [{ cookie: "" }, { path: "/challenge/" }]) {
    assert.deepEqual((await run(read, options)).calls, [origin + "/"]);
  }
  const check = await run({ action: "check" });
  assert.deepEqual(check.calls, [origin + "/"]);
  assert.equal(check.out.signed_in, true);
  const limited = await run(read, { fetch: () => ({ status: 429, url: origin + info }) });
  assert.deepEqual(limited.calls, [origin + "/", info]);
  assert.equal(limited.out.info.status, 429);
});

test("a malformed second search answer is not a stalled scroll", async () => {
  const results = [fixture.search[0], '{"data":{"xdt_fbsearch__top_serp_graphql":'];
  const { out } = await run(search, { results });
  assert.equal(out.search[1].body, null);
  assert.ok(!out.stalled);
});

test("a server error on the scroll is not the end of the results", async () => {
  const { out } = await run(search, { results: [fixture.search[0], "<html>"], secondStatus: 503 });
  assert.equal(out.search[1].status, 503);
  assert.ok(!out.stalled);
  assert.ok((await run(search, { results: [fixture.search[0], "<html>"] })).out.stalled);
});

test("a tab that fails on the scroll keeps the first page", async () => {
  const { out } = await run(search, { wheelError: new Error("tab closed") });
  assert.deepEqual(out.search.map(answer => answer.status), [200, null]);
  assert.ok(!out.stalled);
});

test("empty grid with another page still scrolls", async () => {
  const results = structuredClone(fixture.search);
  results[0].data.xdt_fbsearch__top_serp_graphql.edges = [];
  assert.equal((await run(search, { results })).out.search.length, 2);
});

test("a login form overrides a stale cookie; a rate-limit login retains the signal, not the URL", async () => {
  const check = { action: "check" };
  assert.equal((await run(check, { login: true })).out.signed_in, false);
  const { out } = await run(check, { path: "/accounts/login/", query: "?is_from_rle&next=private" });
  assert.equal(out.rate_limited, true);
  assert.ok(!JSON.stringify(out).includes("private"));
});

test("a 429 survives a simultaneous captcha", async () => {
  const { out } = await run(read, { captchaAfter: comments, fetch: url => ({
    status: url === info ? 200 : 429, url: origin + url, text: () => JSON.stringify(fixture.info),
  }) });
  assert.ok(out.blocked && out.rate_limited);
});

test("a fresh cursor advances past duplicate-only comments", async () => {
  const { out } = await run(read, { fetch(url) {
    const body = url === info ? fixture.info : structuredClone(fixture.comments);
    if (url.endsWith("=cursor")) body.next_min_id = "second";
    if (url.endsWith("=second")) body.comments[0].pk = "4";
    return { status: 200, url: origin + url, text: () => JSON.stringify(body) };
  } });
  assert.equal(out.comments[2].body.comments[0].pk, "4");
});

test("a later 429 stays on its comment page so earlier counts and comments survive", async () => {
  const { out } = await run(read, { fetch: url => ({
    status: url.includes("min_id=") ? 429 : 200, url: origin + url,
    text: () => JSON.stringify(url === info ? fixture.info : fixture.comments),
  }) });
  assert.ok(!out.rate_limited);
  assert.equal(out.comments[1].status, 429);
});

test("a slashless rate-limit login stops navigation and media reads", async () => {
  const path = "/accounts/login", query = "?is_from_rle";
  const navigation = await run(read, { path, query });
  assert.ok(navigation.out.rate_limited);
  assert.deepEqual(navigation.calls, [origin + "/"]);
  const media = await run(read, { fetch: () => ({ status: 200, url: origin + path + query, text: () => "login" }) });
  assert.ok(media.out.info.rate_limited);
  assert.deepEqual(media.calls, [origin + "/", info]);
});

test("a challenge instead of a second search page is not a stall", async () => {
  const results = [fixture.search[0], { message: "challenge_required", status: "fail" }];
  const { out } = await run(search, { results });
  assert.equal(out.search[1].body.message, "challenge_required");
  assert.ok(!out.stalled);
});

test("malformed rows stop paging before the next scroll or fetch", async () => {
  const results = structuredClone(fixture.search);
  results[0].data.xdt_fbsearch__top_serp_graphql.edges[0].node = { new_items: [] };
  assert.deepEqual((await run(search, { results })).calls, [search.url]);
  const { calls } = await run(read, { fetch: url => ({
    status: 200, url: origin + url,
    text: () => JSON.stringify(url === info ? fixture.info : { ...fixture.comments, comments: [{}] }),
  }) });
  assert.deepEqual(calls, [origin + "/", info, comments]);
});
