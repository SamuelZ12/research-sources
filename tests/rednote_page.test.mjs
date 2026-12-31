import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const script = readFileSync(new URL("../src/rsrc/channels/rednote_page.js", import.meta.url), "utf8");
const fixture = JSON.parse(readFileSync(new URL("./fixtures/rednote.json", import.meta.url)));
const search = { action: "search", query: "claude code", limit: 40, search_pages: 2, sort: "general" };
const read = { action: "read", id: "6b153a6700000000150256bc", token: "FIXTURE_TOKEN=", comments: 20, comment_pages: 6 };
const check = { action: "check" };
const paths = { login: "v2/user/me", search: "v1/search/notes", feed: "v1/feed", comments: "v2/comment/page" };

async function run(input, options = {}) {
  const events = [], actions = [], bodies = new Map();
  let now = 10000, enabled = false, closed = false, output, n = 0, scrolls = 0;
  const location = { href: options.href || "https://www.rednote.com/explore" };
  function action(name) {
    if (actions.length) assert.ok(now - actions.at(-1).time >= 2000, `pace before ${name}`);
    actions.push({ name, time: now });
  }
  function emit(method, requestId, params = {}) {
    events.push({ method: "Network." + method, params: { requestId, ...params } });
  }
  function send(kind, body, { post, status = 200, query = "", host = "webapi.rednote.com", delay } = {}) {
    const url = `https://${host}/api/sns/web/${paths[kind]}${query}`;
    const id = String(++n);
    emit("requestWillBeSent", id, { request: { url, postData: JSON.stringify(post) } });
    const finish = () => {
      for (const requestId of ["preflight-" + id, id]) {
        emit("responseReceived", requestId, { response: { status, url } });
        emit("loadingFinished", requestId);
      }
      bodies.set(id, body);
    };
    if (delay) return finish;
    finish();
  }
  let late, oldFeed, targetFeed;
  const page = {
    async cdp(method, params) {
      if (method === "Network.enable") { enabled = true; return; }
      assert.equal(method, "Network.getResponseBody");
      if (!bodies.has(params.requestId)) throw Error("no response body");
      return { base64Encoded: true, body: Buffer.from(JSON.stringify(bodies.get(params.requestId))).toString("base64") };
    },
    async events() {
      const batch = events.splice(0);
      if (targetFeed) { targetFeed(); targetFeed = null; }
      return batch;
    },
    async goto(url) {
      assert.ok(enabled);
      assert.equal(url, "https://www.rednote.com/explore");
      action("load");
      send("login", {}, { host: "evilrednote.com", status: 403 });
      oldFeed = send("feed", { code: 0, data: { items: [] } }, { delay: true });
      const login = structuredClone(fixture.user_me);
      login.data.user_id = login.data.nickname = "VIEWER_SENTINEL";
      if (options.guest) login.data.guest = true;
      send("login", options.login ?? login, { host: "api.xiaohongshu.com" });
    },
    async evaluate(fn, arg) { return fn(arg); },
    keyboard: {
      async type(text) { assert.equal(text, input.query); action("type"); },
      async press(key) {
        assert.equal(key, "Enter");
        send("search", fixture.search_page2, { post: { keyword: "other", page: 1 } });
        send("search", options.first ?? fixture.search_page1, { post: { keyword: input.query, page: 1 }, status: options.status });
        if (options.again) send("search", fixture.search_page1, { post: { keyword: input.query, page: 1 } });
        if (options.page2Down) send("search", {}, { post: { keyword: input.query, page: 2 }, status: 502 });
        send("search", fixture.search_page1, { post: fixture.post });
        if (!options.wheel) late = send("search", input.sort === "general" ? fixture.search_page2 : { code: 999 }, { post: { keyword: input.query, page: 2 }, delay: input.sort !== "general" });
      },
    },
    mouse: {
      async move(x, y) { if (x !== 640) assert.deepEqual([x, y], [25, 5]); },
      async click(x, y) {
        if (x === 5) return;
        assert.deepEqual([x, y], [45, 5]);
        action("sort");
        late();
        send("search", fixture.search_page1, { post: { keyword: input.query, page: 1 } });
        const post = structuredClone(fixture.post);
        if (!input.tag) post.filters[0].tags = ["observed_tag"];
        send("search", { code: 999 }, { post: { ...post, filters: [{ tags: ["other_tag"] }] } });
        send("search", fixture.search_latest_page2_with_post, { post });
        send("search", fixture.search_latest_page2_with_post, { post: { ...post, page: 1 } });
      },
      async wheel() {
        action("wheel");
        if (options.wheelError) throw options.wheelError;
        if (!options.stall) send("search", fixture.search_page2, { post: { keyword: input.query, page: 2 } });
      },
    },
  };
  const router = { push({ path, query }) {
    action("push");
    assert.equal(path, "/explore/" + read.id);
    assert.equal(query.xsec_token, read.token);
    assert.equal(query.xsec_source, "pc_search");
    send("comments", fixture.comments_page1, { query: `?note_id=${read.id}&cursor=` });
    send("comments", { code: 999 }, { query: "?note_id=other" });
    oldFeed();
    send("feed", { code: 0, data: { items: [] } }, { post: { source_note_id: "0".repeat(24) } });
    targetFeed = () => {
      if (options.feedDown) {
        send("feed", { code: 0, data: { items: [{ note_card: { note_id: "0".repeat(24) } }] } });
        send("feed", {}, { post: { source_note_id: read.id }, status: 502 });
        return;
      }
      send("feed", fixture.feed_image_note, { post: { source_note_id: read.id } });
      send("feed", fixture.feed_video_note);
    };
  } };
  const document = {
    querySelectorAll(selector) {
      const x = { "#search-input": 0, ".filter": 20, ".filter-panel .filters .tags > *": 40 }[selector];
      return [{ innerText: input.label + "\nselected", getBoundingClientRect: () => ({ x, y: 0, width: 10, height: 10 }) }];
    },
    querySelector(selector) {
      if (selector.includes("captcha")) return options.captcha;
      if (selector === "#app" && !options.noRouter) return { __vue_app__: { config: { globalProperties: { $router: router } } } };
      if (selector === ".note-scroller") return { scrollHeight: 5000, scrollTo(x, y) {
        assert.deepEqual([x, y], [0, 5000]);
        action("scroll");
        const cursor = scrolls ? String(scrolls) : fixture.comments_page1.data.cursor;
        const body = structuredClone(options.more ? fixture.comments_page1 : fixture.comments_page2_empty);
        if (options.more) body.data.cursor = String(++scrolls);
        send("comments", body, { query: `?note_id=${read.id}&cursor=${cursor}`, status: options.status });
      } };
    },
  };
  await runInNewContext(`(async () => { ${script} })()`, {
    INPUT: { ...input, hosts: ["rednote.com", "www.rednote.com", "xiaohongshu.com", "www.xiaohongshu.com"], pace_ms: 2000, stop_codes: [-100, 300011, 300012], refusals: [403, 429, 461, 471] }, URL, Buffer, document, location,
    Date: { now: () => now }, setTimeout: (resolve, ms) => { now += ms; resolve(); },
    performance: { getEntriesByType: () => [{ responseStatus: options.pageStatus || 200 }] },
    taskSpace: async () => ({ page: () => page, finish({ keep }) { assert.equal(keep.length, 0); closed = true; } }),
    console: { log(line) {
      assert.ok(closed && !output && line.startsWith("RSRC_REDNOTE ") && !line.includes("VIEWER_SENTINEL"));
      output = JSON.parse(line.slice("RSRC_REDNOTE ".length));
    } },
  });
  assert.equal(output.requests, actions.length);
  return { out: output, actions: actions.map(a => a.name) };
}

test("check reports only login state, ignoring unreadable preflights and other domains", async () => {
  assert.equal((await run(check)).out.signed_in, true);
  assert.equal((await run(check, { guest: true })).out.signed_in, false);
  assert.equal((await run(check, { login: {} })).out.signed_in, null);
});

test("search waits for both pages before scrolling, with two scrolls at most", async () => {
  const auto = await run({ ...search, query: " claude code " });
  assert.deepEqual(auto.actions, ["load", "type"]);
  assert.deepEqual(auto.out.search.map(a => a.body), [fixture.search_page1, fixture.search_page2]);
  assert.deepEqual((await run(search, { wheel: true })).actions, ["load", "type", "wheel"]);
  const stalled = await run(search, { wheel: true, stall: true });
  assert.deepEqual(stalled.actions, ["load", "type", "wheel", "wheel"]);
  assert.equal(stalled.out.stalled, true);
  assert.deepEqual((await run({ ...search, limit: 1 }, { wheel: true })).actions, ["load", "type"]);
  assert.deepEqual((await run(search, { first: {}, wheel: true })).out.search, []);
});

test("search scrolls past notes older than since", async () => {
  const notes = fixture.search_page1.data.items.filter(row => row.model_type === "note");
  const times = notes.map(row => parseInt(row.id.slice(0, 8), 16));
  const at = since => run({ ...search, limit: notes.length, since }, { wheel: true });
  assert.deepEqual((await at(Math.min(...times))).actions, ["load", "type"]);
  assert.deepEqual((await at(Math.max(...times) + 1)).actions, ["load", "type", "wheel"]);
});

test("an unreadable answer is a failure only when its status is a server error", async () => {
  for (const [status, recorded] of [[502, 1], [200, 0]]) {
    const { out } = await run(search, { first: {}, status, wheel: true });
    assert.equal(out.failures?.length ?? 0, recorded, `HTTP ${status}`);
  }
});

test("a server error does not fail a search that was answered", async () => {
  const again = await run(search, { first: {}, status: 502, again: true });
  assert.equal(again.out.failures, undefined);
  assert.deepEqual(again.out.search.map(a => a.body), [fixture.search_page1, fixture.search_page2]);
  // Page one was enough, so a failed prefetch of page two is nothing missing. Without it, it is.
  assert.equal((await run({ ...search, limit: 1 }, { page2Down: true, wheel: true })).out.failures, undefined);
  assert.equal((await run(search, { page2Down: true, wheel: true, stall: true })).out.failures[0].status, 502);
});

test("a tab that fails on the scroll keeps the first page", async () => {
  const { out } = await run(search, { wheel: true, wheelError: new Error("tab closed") });
  assert.deepEqual([out.search.length, out.interrupted, out.stalled], [1, true, undefined]);
});

test("another note's feed does not hide a server error on the asked note's", async () => {
  assert.equal((await run(read, { feedDown: true })).out.failures?.[0].status, 502);
});

test("a malformed ID past the limit does not end the search", async () => {
  for (const id of [7, { toString: null }]) {
    const first = structuredClone(fixture.search_page1);
    first.data.items.push({ model_type: "note", id });
    assert.deepEqual((await run({ ...search, limit: 1 }, { first })).out.search[0].body.data.items.at(-1).id, id);
  }
});

test("sort excludes delayed general responses and requires the known latest POST tag", async () => {
  for (const [sort, label, tag] of [["latest", "最新", "time_descending"], ["saves", "最多收藏", null]]) {
    const { out, actions } = await run({ ...search, sort, label, tag });
    assert.deepEqual(actions, ["load", "type", "sort"]);
    assert.deepEqual(out.search.map(a => a.page), [1, 2]);
    assert.deepEqual(out.search.map(a => a.body), Array(2).fill(fixture.search_latest_page2_with_post));
    assert.equal(out.search[0].tag, tag || "observed_tag");
  }
});

test("read routes inside Explore and consumes only the target note's cursor chain", async () => {
  const { out, actions } = await run(read);
  assert.deepEqual(actions, ["load", "push", "scroll"]);
  assert.deepEqual(out.feed.body, fixture.feed_image_note);
  assert.deepEqual(out.comments.map(a => a.body), [fixture.comments_page1, fixture.comments_page2_empty]);
  assert.equal((await run(read, { noRouter: true })).out.feed, null);
  assert.equal((await run(read, { more: true })).out.comments.length, 6);
  assert.equal((await run({ ...read, comments: 0 })).out.comments.length, 0);
  assert.equal((await run({ ...read, comments: 1 })).out.comments.length, 1);
});

test("blocks and guest sessions stop further actions", async () => {
  assert.deepEqual((await run(search, { href: "https://shop.rednote.com/explore" })).actions, ["load"]);
  for (const state of [{ captcha: true }, { pageStatus: 403 }, { href: "https://www.rednote.com/website-login/error?error_code=300011" }]) {
    const { out, actions } = await run(search, state);
    assert.equal(out.blocked, true);
    assert.deepEqual(actions, ["load"]);
    if (state.href) assert.equal(out.url, state.href);
  }
  assert.deepEqual((await run(read, { guest: true })).actions, ["load"]);
  for (const status of [403, 429, 461, 471]) {
    const { out, actions } = await run(search, { status, wheel: true });
    assert.ok(out.blocked);
    assert.deepEqual(actions, ["load", "type"]);
  }
  const refused = await run(search, { first: { code: 300012 }, wheel: true });
  assert.equal(refused.out.failures[0].body.code, 300012);
  assert.deepEqual(refused.actions, ["load", "type"]);
});
