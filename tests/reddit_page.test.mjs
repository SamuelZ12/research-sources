import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../src/rsrc/channels/reddit_page.js", import.meta.url), "utf8");
const states = JSON.parse(readFileSync(new URL("./fixtures/reddit_read_states.json", import.meta.url)));

test("wait for the post or the rendered 404 document", async () => {
  const page = {
    async goto() {},
    async evaluate() { return {}; },
    async waitForFunction(ready, arg, options) {
      assert.equal(options.timeout, 15000);
      for (const [status, heading, visiblePost, expected] of [
        [200, "", false, false], // A real thread can still be loading.
        [200, states.missing.page_text, false, false],
        [404, "", false, false], // The status can precede the error document.
        [404, states.private.community_gate, false, false],
        [404, states.banned.community_gate, false, false],
        [403, "Log in to continue", false, false],
        [404, states.missing.page_text, false, true],
        [200, "", true, true],
      ]) {
        document.querySelector = (selector) => selector === "h1" ? { innerText: heading } :
          visiblePost && selector === "shreddit-post" ? { getClientRects: () => [{}] } : null;
        performance.getEntriesByType = () => [{ responseStatus: status }];
        observations.push([Boolean(ready()), expected]);
      }
    },
  };
  const document = {}, performance = {}, observations = [];
  const task = { page: () => page, async finish() {} };
  await runInNewContext(`(async () => { ${source} })()`, {
    document, performance, INPUT: { action: "read" }, taskSpace: () => task, console: { log() {} },
  });
  assert.equal(observations.length, 8);
  for (const [actual, expected] of observations) assert.equal(actual, expected);
});

const fixture = JSON.parse(readFileSync(new URL("./fixtures/reddit_best_comments.json", import.meta.url)));

test("a visible post does not release a still-rendering focused comment", async () => {
  const focused = JSON.parse(readFileSync(new URL("./fixtures/reddit_comment_read.json", import.meta.url))).focused;
  const [, comment, unrelated] = focused.comments;
  const id = comment.attrs.thingid;
  let rendered = unrelated;
  let bodyText;
  const target = {
    querySelectorAll(selector) {
      if (selector !== '[slot="comment"]') return [];
      return [{ closest: () => ({}), innerText: "A nested reply" },
              ...(bodyText === undefined ? [] : [
                { closest: () => target, innerText: bodyText },
                { closest: () => target, innerText: "Another owned body" },
              ])];
    },
  };
  const document = {
    querySelector: selector => {
      if (selector === "shreddit-post") return { getClientRects: () => [{}] };
      if (selector === `shreddit-comment[thingid="${rendered.attrs.thingid}"]`) return target;
      return null;
    },
  };
  const seen = [];
  const page = {
    async goto() {},
    async evaluate() { return {}; },
    async waitForFunction(ready, arg) {
      seen.push(Boolean(ready(arg)));
      rendered = comment;
      seen.push(Boolean(ready(arg)));
      bodyText = "  ";
      seen.push(Boolean(ready(arg)));
      bodyText = comment.text;
      seen.push(Boolean(ready(arg)));
    },
  };
  await runInNewContext(`(async () => { ${source} })()`, {
    document, performance: { getEntriesByType: () => [{ responseStatus: 200 }] },
    INPUT: { action: "read", comment: id }, console: { log() {} },
    taskSpace: () => ({ page: () => page, async finish() {} }),
  });
  assert.deepEqual(seen, [false, false, false, true]);
});

for (const tree of [true, false]) {
  test(`a focused read reports whether the comment section rendered (${tree})`, async () => {
    let printed;
    const document = {
      querySelector: selector => {
        if (selector === "shreddit-post") return { getClientRects: () => [{}] };
        return selector === "shreddit-comment-tree" && tree ? {} : null;
      },
      querySelectorAll: () => [],
    };
    const page = {
      async goto() {},
      async evaluate(fn, arg) {
        const source = String(fn);
        // readThread and pageState touch more of the page than this replay provides.
        return source.includes("shreddit-comment-tree") ? fn(arg) : {};
      },
      async waitForFunction() { throw new Error("Timeout 15000ms exceeded"); },
    };
    await runInNewContext(`(async () => { ${source} })()`, {
      document, performance: { getEntriesByType: () => [{ responseStatus: 200 }] },
      INPUT: { action: "read", comment: "t1_zzzzzzz" }, console: { log(line) { printed = line; } },
      taskSpace: () => ({ page: () => page, async finish() {} }),
    });
    assert.equal(JSON.parse(printed.slice("RSRC_REDDIT ".length)).comment_tree, tree);
  });
}

test("a focused read fails when the wait for the comment breaks for a reason other than time", async () => {
  const page = {
    async goto() {},
    async evaluate() { return {}; },
    async waitForFunction() { throw new Error("Execution context was destroyed"); },
  };
  let finished = false;
  await assert.rejects(runInNewContext(`(async () => { ${source} })()`, {
    document: {}, performance: { getEntriesByType: () => [{ responseStatus: 200 }] },
    INPUT: { action: "read", comment: "t1_lq6bsnz" }, console: { log() {} },
    taskSpace: () => ({ page: () => page, async finish() { finished = true; } }),
  }), /Execution context was destroyed/);
  assert.equal(finished, true);
});

async function batchReplay(responses, delays, clock = Date, attrs = {}) {
  const requests = [], completes = [], closed = [];
  const pages = responses.map((response, index) => ({
    async evaluate(fn, url) { requests.push(url); },
    async cdp(method, params) {
      await new Promise(resolve => setTimeout(resolve, delays[index]));
      if (response instanceof Error) throw response;
      if (typeof response === "function") return { result: { value: response(params.expression) } };
      completes.push(index);
      return { result: { value: { url: String(index), status: 200, title: "", page_text: "", ...response } } };
    },
  }));
  let next = 1;
  const task = { page: () => pages[0], newPage: async () => pages[next++], finish: async () => closed.push(next) };
  const urls = pages.map((_, i) => String(i));
  let result;
  await runInNewContext(`(async () => { ${source} })()`, {
    INPUT: { action: "batch", urls, attrs, block_markers: ["log in to continue"], rate_markers: [] },
    taskSpace: async () => task, Date: clock, setTimeout,
    console: { log: line => { result = JSON.parse(line.slice("RSRC_REDDIT ".length)); } },
  });
  assert.deepEqual(requests, urls);
  assert.deepEqual(closed, [urls.length]);
  return { result, completes };
}

test("parallel pages retain their request slot when the last thread finishes first", async () => {
  const other = { ...fixture, post: { attrs: { id: "t3_other" } } };
  const { result, completes } = await batchReplay([fixture, other], [10, 0]);
  assert.deepEqual(completes, [1, 0]);
  assert.deepEqual(result.rows.map(row => row.page.post.attrs.id), [fixture.post.attrs.id, "t3_other"]);
});

for (const wall of [{ status: 429 }, { status: 403 }, { login_wall: true },
                    { page_text: "Log in to continue" }]) {
  test("a stop keeps only completed groups and closes the whole space: " + JSON.stringify(wall), async () => {
    const { result } = await batchReplay([wall, fixture, fixture], [5, 25, 0]);
    assert.equal(result.loads, 3);
    assert.ok(result.rows[0].page);
    assert.deepEqual(result.rows[1], { cancelled: true });
    assert.equal(result.rows[2].page.post.attrs.id, fixture.post.attrs.id);
  });
}

test("a gated community does not stop the other threads", async () => {
  const { result } = await batchReplay([{ community_gate: "r/x is private" }, fixture, fixture], [0, 5, 25]);
  assert.equal(result.rows[0].page.community_gate, "r/x is private");
  for (const row of result.rows.slice(1)) assert.equal(row.page.post.attrs.id, fixture.post.attrs.id);
});

test("a private community's form is read from the page, whatever its description says", async () => {
  const read = expression => runInNewContext(expression, {
    document: { title: "", body: { innerText: "Log in to continue" },
                querySelector: selector => selector.includes("#protected-community-modal") ? {} : null },
    location: { href: "https://www.reddit.com/r/x/comments/1/", pathname: "/r/x/comments/1/" },
    performance: { getEntriesByType: () => [{ responseStatus: 200 }] },
  });
  const { result } = await batchReplay([read, fixture], [0, 25]);
  assert.equal(result.rows[0].page.community_gate, "only approved members can view this community");
  assert.equal(result.rows[1].page.post.attrs.id, fixture.post.attrs.id);
});

test("a slow navigation can time out without discarding another thread", async () => {
  const { result } = await batchReplay([new Error("navigation timed out"), fixture], [8, 0]);
  assert.equal(result.rows[0].error, "timeout");
  assert.equal(result.rows[1].page.post.attrs.id, fixture.post.attrs.id);
});

function threadDocument(count, rows) {
  const node = (attrs, text, badges = []) => {
    const el = {
      getAttribute: key => attrs[key] ?? null,
      hasAttribute: key => key in attrs,
      querySelectorAll(selector) {
        if (selector === "shreddit-comment-badges[stickied]") {
          return badges.filter(badge => "stickied" in badge).map(badge => ({
            closest: () => badge.nested ? {} : el,
          }));
        }
        return selector === '[slot="comment"]' && text ? [{ innerText: text, closest: () => el }] : [];
      },
    };
    return el;
  };
  const post = node({ id: rows[0]?.attrs.postid || fixture.post.attrs.id, "comment-count": String(count) });
  const comments = rows.map(row => node(row.attrs, row.text, row.badges));
  const sort = node({ "button-aria-label": fixture.comment_sort });
  return {
    title: "", body: { innerText: "" },
    querySelector: selector => selector === "shreddit-post" ? post : selector.startsWith("shreddit-sort-dropdown") ? sort : null,
    querySelectorAll: selector => selector === "shreddit-comment" ? comments : [],
  };
}

function snapshot(expression, count, rows) {
  return runInNewContext(expression, {
    document: threadDocument(count, rows), location: { href: "https://www.reddit.com/comments/1y0zet7", pathname: "/comments/1y0zet7" },
    performance: { getEntriesByType: () => [{ responseStatus: 200 }] },
  });
}

async function replayTree(count, frames, tick = 100) {
  let calls = 0;
  const attrs = { preview: true, post: ["id", "comment-count"], comment: ["thingid", "postid", "depth"] };
  const read = expression => {
    const frame = frames[Math.min(calls++, frames.length - 1)];
    return snapshot(expression, count, frame);
  };
  const clock = { now: () => calls * tick };
  const { result } = await batchReplay([read], [0], clock, attrs);
  return { page: result.rows[0].page, calls };
}

test("the first readable root does not release a still-rendering thread", async () => {
  const { comments } = fixture;
  const result = await replayTree(91, [comments.slice(0, 1), comments.slice(0, 2), comments]);
  assert.equal(result.calls, 3);
  assert.deepEqual(result.page.comments.map(c => c.text), comments.map(c => c.text));
  assert.equal(result.page.shortfall, undefined);
});

test("two of two finishes immediately; nested replies count only towards completeness", async () => {
  const roots = fixture.comments.slice(0, 2);
  const reply = { ...fixture.comments[2], attrs: { ...fixture.comments[2].attrs, depth: "1" } };
  for (const rows of [roots, [...roots, reply]]) {
    const { page, calls } = await replayTree(rows.length, [rows]);
    assert.equal(calls, 1);
    assert.equal(page.shortfall, "complete");
    assert.equal(page.comments.length, 2);
  }
});

test("an incomplete tree returns its readable snapshot at the deadline", async () => {
  const { page, calls } = await replayTree(91, [fixture.comments.slice(0, 2)], 15000);
  assert.equal(calls, 2);
  assert.equal(page.shortfall, "deadline");
  assert.equal(page.comments.length, 2);
});

test("tombstones and collapsed roots do not displace three later readable roots", async () => {
  const hidden = { attrs: { ...fixture.comments[0].attrs, thingid: "t1_hidden", collapsed: "true" }, text: "hidden" };
  const removed = { attrs: { ...hidden.attrs, thingid: "t1_gone", collapsed: "false" }, text: "[removed]" };
  const { page } = await replayTree(5, [[hidden, removed, ...fixture.comments]]);
  assert.deepEqual(page.comments.map(c => c.text), fixture.comments.map(c => c.text));
});

test("a rendered root with an unpopulated body is not evidence of a complete tree", async () => {
  const rows = fixture.comments.map((c, i) => i === 2 ? { ...c, text: "" } : c);
  const { page, calls } = await replayTree(3, [rows, fixture.comments]);
  assert.equal(calls, 2);
  assert.equal(page.comments.length, 3);
});

// Public attributes and text excerpts from the first four Best roots of r/ClaudeAI 1xzcsdg.
const pinnedThread = JSON.parse(readFileSync(new URL("./fixtures/reddit_pinned_comments.json", import.meta.url)));

test("a pin cannot release the preview while the third unpinned root is loading", async () => {
  const rows = pinnedThread.comments;
  const { page, calls } = await replayTree(90, [rows.slice(0, 3), rows]);
  assert.equal(calls, 2);
  assert.deepEqual(page.comments.map(c => c.text), rows.slice(1).map(c => c.text));
  assert.equal(page.skipped_pinned, 1);
});

test("pins count toward completeness even when every root is pinned", async () => {
  for (const count of [1, 3]) {
    const { page, calls } = await replayTree(count, [pinnedThread.comments.slice(0, count)]);
    assert.equal(calls, 1);
    assert.equal(page.shortfall, "complete");
    assert.equal(page.comments.length, count - 1);
    assert.equal(page.skipped_pinned, 1);
  }
});

test("a human pin is omitted, an unpinned moderator and parent of a pin are eligible", async () => {
  const [mod, normal, op, last] = pinnedThread.comments;
  const rows = [{ ...op, badges: [{ stickied: "" }] }, { ...mod, badges: [{ "distinguished-as": "MODERATOR" }] },
                { ...normal, badges: [{ stickied: "", nested: true }] }, last];
  const { page } = await replayTree(4, [rows]);
  assert.deepEqual(page.comments.map(c => c.text), [mod.text, normal.text, last.text]);
  assert.equal(page.skipped_pinned, 1);
});

test("thread read keeps the pinned record in place with its moderator attribute", async () => {
  const rows = pinnedThread.comments;
  const page = { async goto() {}, async waitForFunction() {}, evaluate: fn => fn(input.attrs) };
  const input = { action: "read", attrs: { post: ["id"], comment: ["thingid", "is-mod-distinguished"] } };
  let result;
  await runInNewContext(`(async () => { ${source} })()`, {
    INPUT: input, taskSpace: () => ({ page: () => page, finish: async () => {} }),
    document: threadDocument(rows.length, rows), performance: { getEntriesByType: () => [] },
    location: { pathname: "/comments/1xzcsdg" },
    console: { log: line => { result = JSON.parse(line.slice("RSRC_REDDIT ".length)); } },
  });
  assert.deepEqual(result.comments.map(c => c.text), rows.map(c => c.text));
  assert.equal(result.comments[0].pinned, true);
  assert.equal(result.comments[0].attrs["is-mod-distinguished"], "");
  assert.equal(result.comments[1].pinned, undefined);
});

const cleanup = readFileSync(new URL("../src/rsrc/channels/reddit_cleanup.js", import.meta.url), "utf8");

async function abandon(spaces) {
  const opened = [], finished = [];
  await runInNewContext(`(async () => { ${cleanup} })()`, {
    INPUT: { space: "rsrc reddit 1-2" },
    listTaskSpaces: async () => spaces,
    taskSpace: async (key) => {
      opened.push(key);
      return { async finish(options) { finished.push([key, options]); } };
    },
  });
  return JSON.parse(JSON.stringify({ opened, finished }));
}

test("cleanup finishes only the command's own space and never opens one", async () => {
  const mine = { id: "s-agent", name: "rsrc reddit 1-2", ownership: "agent" };
  const users = { id: "s-user", name: "rsrc reddit 1-2", ownership: "user" };
  const other = { id: "s-other", name: "rsrc reddit 3-4", ownership: "agent" };
  assert.deepEqual(await abandon([users, other, mine]),
    { opened: ["s-agent"], finished: [["s-agent", { keep: [] }]] });
  assert.deepEqual(await abandon([users, other]), { opened: [], finished: [] });
});

function listingReplay(feed, extra = {}) {
  const card = (n) => {
    const attributes = { id: `t3_${n}`, permalink: `/r/x/comments/${n}/t/`, score: String(n), "user-id": "t2_viewer" };
    return { hasAttribute: (name) => name in attributes, getAttribute: (name) => attributes[name] ?? null };
  };
  let cards = feed.map(card);
  const document = {
    title: "r/x", body: { innerText: "", scrollHeight: 100 },
    querySelector: (selector) => {
      if (selector === "shreddit-feed") return {};
      if (selector === "shreddit-feed shreddit-post") return cards[0] || null;
      return extra[selector] || null;
    },
    querySelectorAll: (selector) => selector === "shreddit-feed shreddit-post" ? cards : [],
  };
  // Each scroll to the bottom renders two more cards, as Reddit's feed does when it loads a page.
  const window = { scrollTo() { cards = [...cards, card(cards.length + 1), card(cards.length + 2)]; } };
  const page = {
    async goto() {},
    async evaluate(fn, arg) { return fn(arg); },
    async waitForFunction(fn, arg) { return fn(arg); },
  };
  return { document, window, page };
}

async function runListing(replay, input, resources = []) {
  let printed;
  await runInNewContext(`(async () => { ${source} })()`, {
    document: replay.document, window: replay.window,
    location: { href: "https://www.reddit.com/r/x/top/?t=day", pathname: "/r/x/top/" },
    performance: { now: () => 1000, getEntriesByType: (type) => type === "resource" ? resources : [{ responseStatus: 200 }] },
    INPUT: { action: "listing", url: "https://www.reddit.com/r/x/top/?t=day", max_scrolls: 4,
             attrs: ["id", "permalink", "score"], ...input },
    console: { log(line) { printed = line; } },
    taskSpace: () => ({ page: () => replay.page, async finish() {} }),
  });
  return JSON.parse(printed.slice("RSRC_REDDIT ".length));
}

test("a listing reads only the asked attributes of the feed's cards and scrolls until the limit", async () => {
  const out = await runListing(listingReplay([1, 2]), { limit: 5 });
  assert.equal(out.posts.length, 6);
  assert.deepEqual(out.posts[0], { attrs: { id: "t3_1", permalink: "/r/x/comments/1/t/", score: "1" } });
  assert.equal(out.loads, 3);
  assert.equal(out.listing_page, true);
  assert.equal(out.search_page, false);
  assert.equal(out.community_gate, undefined);
});

// r/CenturyClub, Dec 21 2026: a private community's own form, with no guard-community-modal.
test("an empty feed reports a private community's request form", async () => {
  const out = await runListing(listingReplay([], { "#protected-community-modal": {} }), { limit: 5 });
  assert.equal(out.community_gate, "only approved members can view this community");
});

test("an empty feed reports the community gate that replaced it and never scrolls", async () => {
  const gate = { textContent: " r/x is a private community " };
  const out = await runListing(listingReplay([], { 'guard-community-modal [slot="title"]': gate }), { limit: 5 });
  assert.deepEqual(out.posts, []);
  assert.equal(out.loads, 1);
  assert.equal(out.community_gate, "r/x is a private community");
});

const answered = (path, responseStatus) => ({ name: "https://www.reddit.com" + path, responseStatus });

// A results page whose results render `late` waits after its tabs, and whose scrolls bring nothing new.
async function runSearch(input, { late = 0, resources = [] } = {}) {
  let waits = 0, printed;
  const unit = { getAttribute: () => null, closest: () => null, querySelector: () => null, querySelectorAll: () => [] };
  const page = {
    async goto() {},
    async evaluate(fn, arg) { return fn(arg); },
    async waitForSelector() {},
    async waitForFunction() { waits++; },
  };
  await runInNewContext(`(async () => { ${source} })()`, {
    document: {
      title: "", body: { innerText: "", scrollHeight: 100 },
      querySelector: (selector) => selector === "search-results-page-tabs" ? {} : null,
      querySelectorAll: () => waits >= late ? [unit] : [],
    },
    window: { scrollTo() {} }, location: { href: "https://www.reddit.com/search/", pathname: "/search/" },
    performance: { now: () => 1000, getEntriesByType: (type) => type === "resource" ? resources : [{ responseStatus: 200 }] },
    INPUT: { action: "search", limit: 5, max_scrolls: 4, ...input },
    console: { log(line) { printed = line; } },
    taskSpace: () => ({ page: () => page, async finish() {} }),
  });
  return JSON.parse(printed.slice("RSRC_REDDIT ".length));
}

for (const comment_search of [false, true]) {
  test(`results that render after the tabs are found (with comments: ${comment_search})`, async () => {
    assert.equal((await runSearch({ comment_search }, { late: 1 })).posts.length, 1);
  });
}

const MORE_RESULTS = "/svc/shreddit/search/?cursor=x", MORE_POSTS = "/svc/shreddit/community-more-posts/top/?after=x";

for (const status of [429, 403]) {
  test(`HTTP ${status} on a request for more results is the page's status`, async () => {
    assert.equal((await runSearch({}, { resources: [answered(MORE_RESULTS, status)] })).status, status);
    const top = await runListing(listingReplay([1, 2]), { limit: 5 }, [answered(MORE_POSTS, status)]);
    assert.equal(top.status, status);
    assert.equal(top.posts.length, 4);
    assert.equal((await runListing(listingReplay([]), { limit: 5 }, [answered(MORE_POSTS, status)])).status, status);
  });
}

test("HTTP 503 on a request for more results counts only when no posts came", async () => {
  assert.equal((await runSearch({}, { resources: [answered(MORE_RESULTS, 503)] })).status, 503);
  assert.equal((await runListing(listingReplay([]), { limit: 5 }, [answered(MORE_POSTS, 503)])).status, 503);
  const stuck = await runListing({ ...listingReplay([1, 2]), window: { scrollTo() {} } }, { limit: 5 }, [answered(MORE_POSTS, 503)]);
  assert.deepEqual([stuck.status, stuck.posts.length], [503, 2]);
  const grown = await runListing(listingReplay([1, 2]), { limit: 5 }, [answered(MORE_POSTS, 503)]);
  assert.deepEqual([grown.status, grown.posts.length], [200, 6]);
  // A later scroll that adds nothing does not bring an error back that new posts made up for.
  for (const [responseEnd, status] of [[900, 200], [1100, 503]]) {
    const replay = listingReplay([1, 2]);
    const { scrollTo } = replay.window;
    let scrolls = 0;
    replay.window.scrollTo = () => { if (!scrolls++) scrollTo(); };
    const ended = await runListing(replay, { limit: 5 }, [{ ...answered(MORE_POSTS, 503), responseEnd }]);
    assert.deepEqual([ended.status, ended.posts.length], [status, 4]);
  }
  // The page asked again and got an answer: nothing is missing.
  assert.equal((await runSearch({}, { resources: [answered(MORE_RESULTS, 503), answered(MORE_RESULTS, 200)] })).status, 200);
});

for (const path of ["/svc/shreddit/comments/r/x/t3_1y0zet7?render-mode=partial", "/svc/shreddit/more-comments/r/x/t3_1y0zet7"]) {
  test(`a refusal of ${path.split("/")[3]} is the read's comments_status`, async () => {
    let printed;
    const document = threadDocument("48", []);
    document.querySelector("shreddit-post").getClientRects = () => [{}];
    await runInNewContext(`(async () => { ${source} })()`, {
      document, location: { href: "", pathname: "/comments/1y0zet7" },
      performance: { getEntriesByType: (type) => type === "resource" ? [answered(path, 429)] : [{ responseStatus: 200 }] },
      INPUT: { action: "read", comments: 20, attrs: { post: ["id"], comment: ["thingid"] } },
      console: { log(line) { printed = line; } },
      taskSpace: () => ({ page: () => ({ async goto() {}, async evaluate(fn, arg) { return fn(arg); }, async waitForFunction() {} }),
                          async finish() {} }),
    });
    const out = JSON.parse(printed.slice("RSRC_REDDIT ".length));
    assert.deepEqual([out.status, out.comments_status], [200, 429]);
  });
}

test("a refused scroll that empties a feed keeps the posts read", async () => {
  const replay = listingReplay([1, 2]);
  const { querySelectorAll } = replay.document;
  let scrolled = false;
  replay.window = { scrollTo() { scrolled = true; } };
  replay.document.querySelectorAll = (selector) => scrolled ? [] : querySelectorAll(selector);
  const out = await runListing(replay, { limit: 5 }, [answered(MORE_POSTS, 429)]);
  assert.deepEqual([out.status, out.posts.length], [429, 2]);
});

// Two posts grow to four beside a 503, then the next scroll leaves `left` of them.
for (const [left, status] of [[0, 503], [1, 503]]) {
  test(`a feed that shrinks to ${left} after a forgiven 503 keeps the posts and reports it`, async () => {
    const replay = listingReplay([1, 2]);
    const { document, window: { scrollTo } } = replay;
    const { querySelectorAll } = document;
    let scrolls = 0;
    replay.window = { scrollTo() { if (!scrolls++) scrollTo(); } };
    document.querySelectorAll = (selector) => scrolls > 1 ? querySelectorAll(selector).slice(0, left) : querySelectorAll(selector);
    const out = await runListing(replay, { limit: 9 }, [{ ...answered(MORE_POSTS, 503), responseEnd: 900 }]);
    assert.deepEqual([out.status, out.posts.length], [status, 4]);
  });
}

test("a feed that empties with no failed request keeps the posts and says so", async () => {
  const replay = listingReplay([1, 2]);
  const { querySelectorAll } = replay.document;
  let scrolled = false;
  replay.window = { scrollTo() { scrolled = true; } };
  replay.document.querySelectorAll = (selector) => scrolled ? [] : querySelectorAll(selector);
  const out = await runListing(replay, { limit: 5 });
  assert.deepEqual([out.status, out.posts.length, out.lost_results], [200, 2, true]);
});

test("a refused request for something else does not fail the results", async () => {
  const resources = [answered("/svc/shreddit/left-nav-communities-controller", 429), answered(MORE_RESULTS, 200),
                     answered(MORE_POSTS, 200), { name: "https://ads.example/x", responseStatus: 403 }];
  assert.equal((await runSearch({}, { resources })).status, 200);
  assert.equal((await runListing(listingReplay([1, 2]), { limit: 5 }, resources)).status, 200);
});

for (const [count, comments, waits] of [["48", 50, true], ["0", 50, false], ["48", 0, false]]) {
  test(`a read asked for ${comments} of ${count} comments ${waits ? "waits" : "does not wait"} for a late section`, async () => {
    let rendered = false, printed;
    const ready = [];
    const document = threadDocument(count, fixture.comments);
    const shells = threadDocument(count, fixture.comments.map(row => ({ ...row, text: null })));
    const { querySelectorAll } = document;
    document.querySelector("shreddit-post").getClientRects = () => [{}];
    document.querySelectorAll = (selector) => (rendered ? querySelectorAll : shells.querySelectorAll)(selector);
    const page = {
      async goto() {},
      async evaluate(fn, arg) { return fn(arg); },
      async waitForFunction(check, arg) {
        ready.push(check(arg));
        if (ready.at(-1)) return;
        rendered = true;  // the comment bodies arrive half a second behind the post
        ready.push(check(arg));
      },
    };
    await runInNewContext(`(async () => { ${source} })()`, {
      document, performance: { getEntriesByType: () => [{ responseStatus: 200 }] },
      location: { href: "", pathname: "/comments/1y0zet7" },
      INPUT: { action: "read", comments, attrs: { post: ["id"], comment: ["thingid"] } },
      console: { log(line) { printed = line; } },
      taskSpace: () => ({ page: () => page, async finish() {} }),
    });
    const out = JSON.parse(printed.slice("RSRC_REDDIT ".length));
    assert.deepEqual(ready, waits ? [true, false, true] : comments ? [true, true] : [true]);
    assert.equal(out.comments.some(comment => comment.text), waits);
  });
}
