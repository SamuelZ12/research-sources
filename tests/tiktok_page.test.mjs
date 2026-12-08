import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../src/rsrc/channels/tiktok_page.js", import.meta.url), "utf8");
const recorded = JSON.parse(readFileSync(new URL("./fixtures/tiktok.json", import.meta.url)));
const VIDEO = "7706642712296000781";
const SEARCH_URL = "https://www.tiktok.com/search/video?q=claude";
const ACCOUNT = { data: { username: "viewer-handle-sentinel" }, message: "success" };

// A fake Ego task space over one fake TikTok page. Time only moves when the script sleeps.
async function run(input, { account = ACCOUNT, searchPages = 3, captchaAfterScroll = 0, gotoError,
  searchStatus = 200, comments = recorded.comments } = {}) {
  let clock = 1_000_000;
  let captcha = false;
  let scrolls = 0;
  let output;
  const log = [];
  const queued = [];
  const finished = [];
  const searchBody = n => ({ ...recorded.search, cursor: 12 * (n + 1), has_more: n + 1 < searchPages ? 1 : 0 });
  const answerSearch = n => {
    const requestId = `search-${n}`;
    queued.push(
      { method: "Network.requestWillBeSent", params: { requestId } },
      { method: "Network.responseReceived", params: { requestId, response: {
        url: `https://www.tiktok.com/api/search/item/full/?aid=1988&cursor=${12 * n}&msToken=x`, status: searchStatus } } },
      { method: "Network.responseReceived", params: { requestId: "other", response: {
        url: "https://www.tiktok.com/api/search/general/preview/?aid=1988", status: 200 } } },
      { method: "Network.loadingFinished", params: { requestId } },
    );
  };
  const fetch = async (url, options) => {
    assert.equal(options.credentials, "include");
    log.push(["fetch", url.split("?")[0], clock]);
    let body;
    if (url.startsWith("/passport/web/account/info/")) body = account;
    else if (url.startsWith("/api/item/detail/")) body = recorded.detail;
    else if (url.startsWith("/api/comment/list/")) {
      const cursor = Number(new URL(url, "https://www.tiktok.com").searchParams.get("cursor"));
      body = comments[cursor === 0 ? 0 : 1];
    }
    return { status: 200, text: async () => JSON.stringify(body) };
  };
  const page = {
    async cdp(method, params) {
      log.push(["cdp", method]);
      if (method === "Network.getResponseBody") {
        const n = Number(params.requestId.split("-")[1]);
        return { body: Buffer.from(JSON.stringify(searchBody(n))).toString("base64"), base64Encoded: true };
      }
      return {};
    },
    async events() { return queued.splice(0); },
    async goto(url, options) {
      assert.equal(options.timeout, 30000);
      log.push(["goto", url, clock]);
      if (gotoError) throw gotoError;
      if (url === SEARCH_URL) answerSearch(0);
    },
    async evaluate(fn, arg) { return fn(arg); },
    mouse: {
      async move() {},
      async wheel(dx, dy) {
        scrolls += 1;
        log.push(["wheel", dy, clock]);
        if (captchaAfterScroll && scrolls >= captchaAfterScroll) captcha = true;
        if (scrolls < searchPages) answerSearch(scrolls);
      },
    },
  };
  const task = { page: label => { assert.equal(label, "p1"); return page; },
                 async finish(options) { assert.equal(options.keep.length, 0); finished.push(true); } };
  const document = {
    title: "TikTok - Make Your Day",
    documentElement: { scrollHeight: 9000 },
    querySelector: selector => (captcha && selector.includes("captcha") ? {} : null),
  };
  const work = runInNewContext(`(async () => { ${source} })()`, {
    INPUT: { space: "test", pace_ms: 1500, block_markers: ["verify you are human"], ...input },
    taskSpace: async name => { assert.equal(name, "test"); return task; },
    document, fetch, Buffer, URL,
    window: { scrollTo() {} },
    performance: { getEntriesByType: () => [{ responseStatus: 200 }] },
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
  return { output, log };
}

const actions = log => log.filter(([kind]) => ["goto", "fetch", "wheel"].includes(kind));

test("search reads the page's own search answers from buffered network events", async () => {
  const { output, log } = await run({ action: "search", url: SEARCH_URL, limit: 36, max_pages: 3 });
  assert.equal(output.search.length, 3);
  for (const [n, answer] of output.search.entries()) {
    assert.equal(answer.status, 200);
    assert.equal(answer.blocked, false);
    assert.deepEqual(answer.body.item_list, recorded.search.item_list);
    assert.equal(answer.body.cursor, 12 * (n + 1));
  }
  assert.deepEqual(log.filter(([kind]) => kind === "cdp").map(([, method]) => method),
    ["Network.enable", "Network.getResponseBody", "Network.getResponseBody", "Network.getResponseBody"]);
  assert.ok(log.findIndex(([kind]) => kind === "goto") > log.findIndex(([, m]) => m === "Network.enable"));
  assert.equal(output.signed_in, true);
  assert.equal(output.requests, 4);
  assert.ok(!JSON.stringify(output).includes("viewer-handle-sentinel"), "the viewer's handle never leaves the page");
});

test("search paces page loads, scrolls and requests at least 1.5 s apart", async () => {
  const { log } = await run({ action: "search", url: SEARCH_URL, limit: 36, max_pages: 3 });
  const times = actions(log).map(([, , at]) => at);
  assert.deepEqual(actions(log).map(([kind]) => kind), ["goto", "fetch", "wheel", "wheel"]);
  for (let i = 1; i < times.length; i++) assert.ok(times[i] - times[i - 1] >= 1500, `gap ${i}`);
});

test("search scrolls only for results it still needs and stops when TikTok has no more", async () => {
  let { log } = await run({ action: "search", url: SEARCH_URL, limit: 3, max_pages: 3 });
  assert.equal(actions(log).filter(([kind]) => kind === "wheel").length, 0);
  ({ log } = await run({ action: "search", url: SEARCH_URL, limit: 36, max_pages: 3 }, { searchPages: 2 }));
  assert.equal(actions(log).filter(([kind]) => kind === "wheel").length, 1);
});

test("search stops at the first captcha and keeps what it read", async () => {
  const { output, log } = await run({ action: "search", url: SEARCH_URL, limit: 36, max_pages: 3 },
    { captchaAfterScroll: 1 });
  assert.deepEqual(output.search.map(a => a.blocked), [false, true]);
  assert.equal(actions(log).filter(([kind]) => kind === "wheel").length, 1);
});

test("search stops at a refused answer", async () => {
  const { output, log } = await run({ action: "search", url: SEARCH_URL, limit: 36, max_pages: 3 },
    { searchStatus: 429 });
  assert.equal(output.search.length, 1);
  assert.equal(output.search[0].status, 429);
  assert.equal(actions(log).filter(([kind]) => kind === "wheel").length, 0);
});

test("read fetches details and pages comments by cursor from /explore", async () => {
  const { output, log } = await run({ action: "read", id: VIDEO, comments: 20, comment_requests: 2 });
  assert.equal(log.find(([kind]) => kind === "goto")[1], "https://www.tiktok.com/explore");
  assert.deepEqual(actions(log).map(([kind, url]) => [kind, url]), [
    ["goto", "https://www.tiktok.com/explore"], ["fetch", "/passport/web/account/info/"],
    ["fetch", "/api/item/detail/"], ["fetch", "/api/comment/list/"], ["fetch", "/api/comment/list/"]]);
  const times = actions(log).map(([, , at]) => at);
  for (let i = 1; i < times.length; i++) assert.ok(times[i] - times[i - 1] >= 1500, `gap ${i}`);
  assert.deepEqual(output.detail.body, recorded.detail);
  assert.deepEqual(output.comments.map(a => a.body), recorded.comments);
  assert.ok(!JSON.stringify(output).includes("viewer-handle-sentinel"));
});

test("read with no comments asked makes no comment request", async () => {
  const { output, log } = await run({ action: "read", id: VIDEO, comments: 0, comment_requests: 0 });
  assert.deepEqual(output.comments, []);
  assert.ok(!log.some(([, url]) => url === "/api/comment/list/"));
});

test("read stops comment paging at the request budget", async () => {
  const pages = [{ ...recorded.comments[0] }, { ...recorded.comments[1], has_more: 1 }];
  const { output } = await run({ action: "read", id: VIDEO, comments: 100, comment_requests: 2 }, { comments: pages });
  assert.equal(output.comments.length, 2);
});

test("a signed-out session reads nothing past the account check", async () => {
  const { output, log } = await run({ action: "read", id: VIDEO, comments: 20, comment_requests: 2 },
    { account: { data: { captcha: "", error_code: 4 }, message: "error" } });
  assert.equal(output.signed_in, false);
  assert.equal(output.detail, undefined);
  assert.ok(!log.some(([, url]) => url === "/api/item/detail/"));
});

test("check loads /explore and reports only whether TikTok is signed in", async () => {
  const { output, log } = await run({ action: "check" });
  assert.deepEqual(actions(log).map(([kind]) => kind), ["goto", "fetch"]);
  assert.deepEqual(output, { status: 200, blocked: false, signed_in: true, account_status: 200, requests: 2 });
});

test("a failed page load still finishes the task space", async () => {
  await run({ action: "search", url: SEARCH_URL, limit: 12, max_pages: 3 }, { gotoError: new Error("navigation failed") });
  await run({ action: "read", id: VIDEO, comments: 20, comment_requests: 2 }, { gotoError: new Error("navigation failed") });
});
