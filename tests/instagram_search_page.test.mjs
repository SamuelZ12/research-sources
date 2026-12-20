import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../src/rsrc/channels/instagram_search_page.js", import.meta.url), "utf8");
const fixture = JSON.parse(readFileSync(new URL("./fixtures/instagram.json", import.meta.url)));
const origin = "https://www.instagram.com";
const search = { action: "search", url: origin + "/explore/search/keyword/?q=desk", limit: 48 };

async function run(input, { path = "/", cookie = "ds_user_id=123456", status = 200, results = fixture.search,
  fetch, graphql = 200 } = {}) {
  const calls = [], events = [], lines = [];
  let time = 5000, enabled = false, closed = false;
  function serve(id) {
    if (!enabled) return;
    for (const requestId of ["other", id]) {
      const response = { url: origin + "/api/graphql", status: graphql };
      events.push({ method: "Network.responseReceived", params: { requestId, response } },
        { method: "Network.loadingFinished", params: { requestId } });
    }
  }
  const page = {
    async cdp(method, params) {
      if (method === "Network.enable") enabled = true;
      else {
        assert.equal(method, "Network.getResponseBody");
        const body = JSON.stringify(results[params.requestId] || { data: { other: true } });
        return { body: Buffer.from(body).toString("base64"), base64Encoded: true };
      }
    },
    events: () => events.splice(0),
    evaluate: (fn, arg) => fn(arg),
    goto(url) { calls.push([url, time]); serve("0"); },
    mouse: { move() {}, wheel() { calls.push(["wheel", time]); serve("1"); } },
  };
  await runInNewContext(`(async () => {${source}\n})()`, {
    INPUT: { ...input, pace_ms: 1500 }, Buffer, URL, URLSearchParams,
    taskSpace: () => ({ page: () => page, finish({ keep }) { closed = keep.length === 0; } }),
    Date: { now: () => time }, setTimeout(fn, ms) { time += ms; fn(); },
    document: { cookie, querySelector: () => null }, location: { origin, pathname: path },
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
