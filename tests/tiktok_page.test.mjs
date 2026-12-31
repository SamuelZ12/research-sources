import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../src/rsrc/channels/tiktok_page.js", import.meta.url), "utf8");
const recorded = JSON.parse(readFileSync(new URL("./fixtures/tiktok.json", import.meta.url)));
const VIDEO = "7706642712296000781";
const SEARCH_URL = "https://www.tiktok.com/search/video?q=claude";
const SENTINEL = "viewer-handle-sentinel";
const ACCOUNT = { data: { username: SENTINEL, user_id: "1" }, message: "success" };
const SIGNED_OUT = { data: { description: "session expired, please sign in again", error_code: 13, name: "session_expired" }, message: "error" };
const SEARCH = { action: "search", url: SEARCH_URL, limit: 36, max_pages: 3 };
const READ = { action: "read", url: `https://www.tiktok.com/@creator1/video/${VIDEO}`, id: VIDEO, comments: 20, comment_page: 20, comment_requests: 2 };

// One result page: the recorded items (one ad, three videos) under ids of page `n`.
function searchPage(n, hasMore, ids) {
  const items = recorded.search.item_list.map((item, i) =>
    ({ ...item, id: ids?.[i] ?? `70000000000000${String(n).padStart(2, "0")}${String(i).padStart(3, "0")}` }));
  return { status_code: 0, item_list: items, has_more: hasMore ? 1 : 0, cursor: 12 * (n + 1) };
}
const pages = count => Array.from({ length: count }, (_, n) => searchPage(n, n + 1 < count));
const commentPages = { 0: recorded.comments[0], [recorded.comments[0].cursor]: recorded.comments[1] };

// A fake Ego task space over one fake TikTok page. Time only moves when the script sleeps.
//   captcha: "load" | "account" | "scroll": a captcha appears then, in place of any search answer.
async function run(input, { account = ACCOUNT, results = pages(3), searchStatus = 200, wheelLoads = true,
  captcha: captchaAt, title = "TikTok - Make Your Day", gotoError, otherHost, detail = recorded.detail,
  failBody, failStatus = 429, pageStatus = 200, lost, cutOff, nextLost, wheelError, tabFailsAtCursor, comments = commentPages } = {}) {
  let clock = 1_000_000;
  let captcha = captchaAt === "load";
  let served = 0;
  let output;
  const log = [];
  const queued = [];
  const finished = [];
  const cursors = [];
  // Ego buffers network events only once tracking is on, so an answer served before that is lost.
  const serveSearch = () => {
    if (!log.some(([kind, method]) => kind === "cdp" && method === "Network.enable")) { served += 1; return; }
    const requestId = `search-${served}`;
    if (lost && served === 0) {
      const request = { url: "https://www.tiktok.com/api/search/item/full/?aid=1988" };
      queued.push({ method: "Network.requestWillBeSent", params: { requestId, request } },
        { method: "Network.loadingFailed", params: { requestId, canceled: lost === "canceled" } });
      if (lost !== "resent") return;
    }
    if (cutOff && served === 0) queued.push(
      { method: "Network.responseReceived", params: { requestId: "cut", response: {
        url: "https://www.tiktok.com/api/search/item/full/?aid=1988", status: 200 } } },
      { method: "Network.loadingFailed", params: { requestId: "cut" } });
    if (otherHost) queued.push({ method: "Network.responseReceived", params: { requestId: "elsewhere", response: {
      url: "https://evil.example/api/search/item/full/?aid=1988", status: 429 } } });
    queued.push(
      { method: "Network.requestWillBeSent", params: { requestId } },
      { method: "Network.responseReceived", params: { requestId, response: {
        url: `https://www.tiktok.com/api/search/item/full/?aid=1988&cursor=${12 * served}`,
        status: served === 0 ? searchStatus : 200 } } },
      { method: "Network.responseReceived", params: { requestId: "other", response: {
        url: "https://www.tiktok.com/api/search/general/preview/?aid=1988", status: 200 } } },
      { method: "Network.loadingFinished", params: { requestId } },
    );
    if (nextLost) queued.push(
      { method: "Network.requestWillBeSent", params: { requestId: "next", request: { url: "https://www.tiktok.com/api/search/item/full/" } } },
      { method: "Network.loadingFailed", params: { requestId: "next" } });
    served += 1;
  };
  const scrolled = () => {
    if (captchaAt === "scroll") captcha = true;
    else if (served < results.length) serveSearch();
  };
  const fetch = async (url, options) => {
    assert.equal(options.credentials, "include");
    const path = url.split("?")[0];
    log.push(["fetch", path, clock]);
    let body;
    let status = 200;
    if (path === "/passport/web/account/info/") {
      body = account;
      if (captchaAt === "account") captcha = true;
    } else if (path === "/api/comment/list/") {
      const query = new URL(url, "https://www.tiktok.com").searchParams;
      log.push(["count", query.get("count")]);
      cursors.push(query.get("cursor"));
      body = comments[query.get("cursor")];
    }
    if (failBody === path) {
      return { status: failStatus, text: async () => { throw new Error("stream reset"); } };
    }
    return { status, text: async () => body === "" ? "" : JSON.stringify(body) };
  };
  const page = {
    async cdp(method, params) {
      log.push(["cdp", method]);
      if (method === "Network.getResponseBody") {
        const n = Number(params.requestId.split("-")[1]);
        return { body: Buffer.from(JSON.stringify(results[n])).toString("base64"), base64Encoded: true };
      }
      return {};
    },
    async events() { return queued.splice(0); },
    async goto(url, options) {
      assert.equal(options.timeout, 30000);
      log.push(["goto", url, clock]);
      if (gotoError) throw gotoError;
      if (url === input.url && input.action === "search" && !captcha) serveSearch();
    },
    // What crosses back from the page to Node: never the viewer's account.
    async evaluate(fn, arg) {
      if (tabFailsAtCursor !== undefined && String(arg).includes(`cursor=${tabFailsAtCursor}`)) throw new Error("tab closed");
      const value = await fn(arg);
      assert.ok(!JSON.stringify(value ?? null).includes(SENTINEL), "the account body stays in the page");
      return value;
    },
    mouse: {
      async move() {},
      async wheel(dx, dy) {
        log.push(["wheel", dy, clock]);
        if (wheelError) throw wheelError;
        if (wheelLoads) scrolled();
      },
    },
  };
  const task = { page: label => { assert.equal(label, "p1"); return page; },
                 async finish(options) { assert.equal(options.keep.length, 0); finished.push(true); } };
  const document = {
    title,
    // The page's own data also describes the viewer, which must not leave the page.
    getElementById: id => input.action === "read" && detail && id === "__UNIVERSAL_DATA_FOR_REHYDRATION__" ? { textContent: JSON.stringify({
      __DEFAULT_SCOPE__: { "webapp.app-context": { user: { uniqueId: SENTINEL } }, "webapp.video-detail": detail } }) } : null,
    documentElement: { scrollHeight: 9000 },
    querySelector: selector => (captcha && selector.includes("captcha") ? {} : null),
  };
  const work = runInNewContext(`(async () => { ${source} })()`, {
    INPUT: { space: "test", pace_ms: 1500, block_markers: ["access denied", "verify you are human"], ...input },
    taskSpace: async name => { assert.equal(name, "test"); return task; },
    document, fetch, Buffer, URL,
    window: { scrollTo() { log.push(["jump", null, clock]); scrolled(); } },
    performance: { getEntriesByType: () => [{ responseStatus: pageStatus }] },
    Date: { now: () => clock },
    setTimeout: (resolve, ms) => { clock += ms; resolve(); },
    console: { log(line) {
      assert.ok(line.startsWith("RSRC_TIKTOK "));
      output = JSON.parse(line.slice("RSRC_TIKTOK ".length));
    } },
  });
  if (gotoError) {
    await assert.rejects(work, gotoError);
    assert.equal(output, undefined);
  } else {
    await work;
  }
  assert.equal(finished.length, 1, "the task space is finished exactly once");
  return { output, log, cursors };
}

const actions = log => log.filter(([kind]) => ["goto", "fetch", "wheel", "jump"].includes(kind));
const kinds = log => actions(log).map(([kind]) => kind);
const count = (log, kind) => kinds(log).filter(k => k === kind).length;
const fetched = (log, path) => log.some(([kind, url]) => kind === "fetch" && url === path);
const paced = log => {
  const times = actions(log).map(([, , at]) => at);
  for (let i = 1; i < times.length; i++) assert.ok(times[i] - times[i - 1] >= 1500, `gap ${i}`);
};

test("search reads the page's own search answers from buffered network events", async () => {
  const { output, log } = await run(SEARCH, { otherHost: true });
  assert.equal(output.search.length, 3);
  for (const [n, answer] of output.search.entries()) {
    assert.equal(answer.status, 200, "a same-path answer from another host is ignored");
    assert.equal(answer.blocked, false);
    assert.deepEqual(answer.body, pages(3)[n]);
  }
  assert.deepEqual(log.filter(([kind]) => kind === "cdp").map(([, method]) => method),
    ["Network.enable", "Network.getResponseBody", "Network.getResponseBody", "Network.getResponseBody"]);
  assert.equal(output.signed_in, true);
  assert.equal(output.requests, 4);
  assert.ok(!JSON.stringify(output).includes(SENTINEL));
});

test("search paces page loads, scrolls and requests at least 1.5 s apart", async () => {
  const { log } = await run(SEARCH);
  assert.deepEqual(kinds(log), ["goto", "fetch", "wheel", "wheel"]);
  paced(log);
});

test("a jump to the bottom is tried, paced and counted, only when the wheel loads nothing", async () => {
  const { output, log } = await run(SEARCH, { wheelLoads: false });
  assert.deepEqual(kinds(log), ["goto", "fetch", "wheel", "jump", "wheel", "jump"]);
  paced(log);
  assert.equal(output.search.length, 3);
  assert.equal(output.requests, 6);
});

test("search stops at its page budget while TikTok still has more", async () => {
  const { output, log } = await run(SEARCH, { results: pages(4) });
  assert.equal(count(log, "wheel"), 2);
  assert.equal(output.search.length, 3);
  assert.equal(output.search.at(-1).body.has_more, 1);
});

test("search scrolls only for distinct videos it still needs", async () => {
  let { log } = await run({ ...SEARCH, limit: 3 });
  assert.equal(count(log, "wheel"), 0);
  ({ log } = await run(SEARCH, { results: pages(2) }));
  assert.equal(count(log, "wheel"), 1);
  // Page two repeats a video of page one and holds a null row: 5 distinct videos, not 6.
  const first = searchPage(0, true, ["7000000000000000000", "7000000000000000001", "7000000000000000002", "7000000000000000003"]);
  const second = searchPage(1, true, ["7100000000000000000", "7000000000000000003", "7100000000000000002", "7100000000000000003"]);
  second.item_list.push(null);
  ({ log } = await run({ ...SEARCH, limit: 6 }, { results: [first, second, searchPage(2, false)] }));
  assert.equal(count(log, "wheel"), 2);
});

test("search scrolls past videos older than since", async () => {
  const since = 1_796_083_200;
  const dated = (n, createTime, hasMore) => {
    const page = searchPage(n, hasMore);
    page.item_list = page.item_list.map(item => ({ ...item, createTime }));
    return page;
  };
  const results = [dated(0, since - 1, true), dated(1, since, true), dated(2, since, false)];
  const { output, log } = await run({ ...SEARCH, limit: 3, since }, { results });
  assert.equal(output.search.length, 2);
  assert.equal(count(log, "wheel"), 1);
});

test("search makes no request after a refused first answer", async () => {
  for (const searchStatus of [401, 403, 429]) {
    const { output, log } = await run(SEARCH, { searchStatus });
    assert.equal(output.search.length, 1);
    assert.equal(output.search[0].status, searchStatus);
    assert.deepEqual(kinds(log), ["goto"]);
  }
});

test("a captcha in place of the first results is a blocked answer, with no request after it", async () => {
  const { output, log } = await run(SEARCH, { captcha: "load" });
  assert.equal(output.blocked, true);
  assert.deepEqual(kinds(log), ["goto"]);
});

test("a captcha in place of later results is a blocked answer after the pages read", async () => {
  const { output, log } = await run(SEARCH, { captcha: "scroll" });
  assert.deepEqual(output.search.map(a => a.blocked), [false, true]);
  assert.equal(output.search[1].body, null);
  assert.deepEqual(kinds(log), ["goto", "fetch", "wheel"], "no fallback scroll after the captcha");
  assert.equal(output.stalled, undefined);
});

test("a captcha during the account check stops search and read before another request", async () => {
  let { output, log } = await run(SEARCH, { captcha: "account" });
  assert.deepEqual(output.search.map(a => a.blocked), [false, true]);
  assert.deepEqual(kinds(log), ["goto", "fetch"]);
  ({ output, log } = await run(READ, { captcha: "account" }));
  assert.equal(output.blocked, true);
  assert.ok(!fetched(log, "/api/comment/list/"));
  ({ output } = await run({ action: "check" }, { captcha: "account" }));
  assert.equal(output.blocked, true);
});

test("a block phrase in the title is a block unless the search query holds it", async () => {
  const title = "access denied | TikTok";
  const echoed = { ...SEARCH, url: "https://www.tiktok.com/search/video?q=Access%20Denied" };
  let { output } = await run(echoed, { title });
  assert.equal(output.blocked, false);
  assert.equal(output.search.length, 3);
  ({ output } = await run(SEARCH, { title }));
  assert.equal(output.blocked, true);
  assert.deepEqual(output.search, []);
  ({ output } = await run(READ, { title, detail: null }));
  assert.equal(output.blocked, true);
  assert.equal(output.detail, undefined);
  // A video whose caption holds the phrase still has its details in the page.
  ({ output } = await run(READ, { title }));
  assert.equal(output.blocked, false);
  assert.equal(output.comments.length, 2);
});

test("signed_in is false only for TikTok's signed-out answer", async () => {
  let { output } = await run({ action: "check" }, { account: SIGNED_OUT });
  assert.equal(output.signed_in, false);
  for (const account of [{}, { data: {} }, { data: { error_code: 7 }, message: "error" }, null]) {
    ({ output } = await run({ action: "check" }, { account }));
    assert.equal(output.signed_in, null, JSON.stringify(account));
  }
});

test("a failed body read keeps the HTTP status", async () => {
  const { output, log } = await run(READ, { failBody: "/api/comment/list/" });
  assert.deepEqual(output.comments, [{ status: 429, body: null, blocked: false }]);
  assert.equal(count(log, "fetch"), 2);
});

test("a 200 whose body was cut short is no answer", async () => {
  let { output } = await run(READ, { failBody: "/api/comment/list/", failStatus: 200 });
  assert.deepEqual(output.comments, [{ status: null, body: null, blocked: false }]);
  ({ output } = await run({ action: "check" }, { failBody: "/passport/web/account/info/", failStatus: 200 }));
  assert.deepEqual([output.signed_in, output.account_status], [null, null]);
});

test("a search request that got no answer is told apart from one never sent", async () => {
  assert.deepEqual((await run(SEARCH, { lost: true })).output.search, [{ status: null, body: null, blocked: false }]);
  assert.deepEqual((await run(SEARCH, { lost: "canceled" })).output.search, []);
});

test("a dropped search request that was sent again does not fail later pages", async () => {
  const { output } = await run(SEARCH, { lost: "resent", results: pages(1).map(page => ({ ...page, has_more: 1 })) });
  assert.deepEqual(output.search.map(answer => answer.status), [200]);
  assert.equal(output.stalled, true);
});

test("an empty 200 is marked as one", async () => {
  const { output } = await run(READ, { comments: { 0: "" } });
  assert.deepEqual(output.comments, [{ status: 200, body: null, empty: true, blocked: false }]);
});

test("a search answer cut off after its headers gives way to the one sent again", async () => {
  const { output } = await run(SEARCH, { cutOff: true });
  assert.deepEqual(output.search.map(answer => answer.body), pages(3));
});

test("a next-page request that fails with the answer before it is not a stall", async () => {
  const { output } = await run(SEARCH, { nextLost: true, results: [{ ...pages(1)[0], has_more: 1 }] });
  assert.deepEqual(output.search.map(answer => answer.status), [200, null]);
  assert.equal(output.stalled, undefined);
});

test("a tab that fails on a later scroll keeps the pages already read", async () => {
  const { output } = await run(SEARCH, { wheelError: new Error("tab closed") });
  assert.deepEqual(output.search.map(answer => answer.status), [200, null]);
});

test("a tab that fails on a later comment page keeps the video and the comments read", async () => {
  const { output } = await run(READ, { tabFailsAtCursor: recorded.comments[0].cursor });
  assert.equal(output.detail.body.itemInfo.itemStruct.id, VIDEO);
  assert.deepEqual(output.comments.map(answer => answer.status), [200, null]);
});

test("read takes details from the page and pages comments by each cursor TikTok sends", async () => {
  const { output, log, cursors } = await run({ ...READ, comment_page: 7 });
  assert.deepEqual(actions(log).map(([kind, url]) => [kind, url]), [
    ["goto", READ.url], ["fetch", "/passport/web/account/info/"],
    ["fetch", "/api/comment/list/"], ["fetch", "/api/comment/list/"]]);
  paced(log);
  assert.deepEqual(cursors, ["0", String(recorded.comments[0].cursor)]);
  assert.deepEqual(log.filter(([kind]) => kind === "count").map(([, value]) => value), ["7", "7"]);
  assert.deepEqual(output.detail.body, recorded.detail);
  assert.deepEqual(output.comments.map(a => a.body), recorded.comments);
  assert.ok(!JSON.stringify(output).includes(SENTINEL));
});

test("read with no comments asked makes no comment request", async () => {
  const { output, log } = await run({ ...READ, comments: 0, comment_requests: 0 });
  assert.deepEqual(output.comments, []);
  assert.ok(!fetched(log, "/api/comment/list/"));
});

test("comment paging stops at the request budget, a repeated cursor or a missing one", async () => {
  const more = { ...recorded.comments[1], has_more: 1, cursor: 9 };
  let { cursors } = await run({ ...READ, comments: 100, comment_requests: 2 }, { comments: { ...commentPages, 3: more } });
  assert.deepEqual(cursors, ["0", "3"]);
  for (const cursor of [0, undefined, "3"]) {
    ({ cursors } = await run({ ...READ, comments: 100, comment_requests: 6 },
      { comments: { 0: { ...recorded.comments[0], cursor } } }));
    assert.deepEqual(cursors, ["0"], `cursor ${cursor}`);
  }
});

test("comment paging counts distinct comments of this video", async () => {
  const [a, b, c] = recorded.comments[0].comments;
  const [d, e] = recorded.comments[1].comments;
  const elsewhere = { ...e, cid: "7999999999999999999", aweme_id: "7000000000000000000" };
  const comments = {
    0: { status_code: 0, comments: [a, b, c], cursor: 3, has_more: 1 },
    3: { status_code: 0, comments: [c, d, null, elsewhere], cursor: 7, has_more: 1 },
    7: { status_code: 0, comments: [e], cursor: 8, has_more: 0 },
  };
  const { cursors } = await run({ ...READ, comments: 5, comment_requests: 3 }, { comments });
  assert.deepEqual(cursors, ["0", "3", "7"]);
});

test("a comment page without a list ends the paging", async () => {
  const comments = { 0: { status_code: 0, comments: null, cursor: 3, has_more: 1 }, 3: { status_code: 0, comments: [], cursor: 7, has_more: 0 } };
  const { cursors } = await run({ ...READ, comments: 5, comment_requests: 3 }, { comments });
  assert.deepEqual(cursors, ["0"]);
});

test("comments are read without readable details, but not for a missing or another video", async () => {
  const item = recorded.detail.itemInfo.itemStruct;
  const authorless = { ...recorded.detail, itemInfo: { itemStruct: { ...item, author: {} } } };
  for (const detail of [null, {}, authorless]) {
    const { output, log } = await run(READ, { detail });
    assert.deepEqual(output.detail.body, detail);
    assert.ok(fetched(log, "/api/comment/list/"), JSON.stringify(detail)?.slice(0, 80));
  }
  const other = { ...recorded.detail, itemInfo: { itemStruct: { ...item, id: "7000000000000000000" } } };
  for (const detail of [other, { statusCode: 10204, statusMsg: "" }, { ...recorded.detail, status_code: 10204 }]) {
    const { log } = await run(READ, { detail });
    assert.ok(!fetched(log, "/api/comment/list/"), JSON.stringify(detail).slice(0, 80));
  }
});

test("readable details count as answered when the document's status is 404", async () => {
  assert.equal((await run(READ, { pageStatus: 404 })).output.detail.status, 200);
  for (const detail of [null, {}]) assert.equal((await run(READ, { pageStatus: 404, detail })).output.detail.status, 404);
});

test("a signed-out session reads nothing past the account check", async () => {
  const { output, log } = await run(READ, { account: SIGNED_OUT });
  assert.equal(output.signed_in, false);
  assert.equal(output.detail, undefined);
  assert.ok(!fetched(log, "/api/comment/list/"));
});

test("check loads /explore and reports only whether TikTok is signed in", async () => {
  const { output, log } = await run({ action: "check" });
  assert.deepEqual(kinds(log), ["goto", "fetch"]);
  assert.deepEqual(output, { status: 200, blocked: false, signed_in: true, account_status: 200, requests: 2 });
});

test("a failed page load still finishes the task space", async () => {
  await run({ ...SEARCH, limit: 12 }, { gotoError: new Error("navigation failed") });
  await run(READ, { gotoError: new Error("navigation failed") });
});
