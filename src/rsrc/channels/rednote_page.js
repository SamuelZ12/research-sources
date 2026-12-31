// Ego Lite runs this with INPUT prepended. RedNote signs the page's own requests.
const routes = new Map([
  ["/api/sns/web/v2/user/me", "login"],
  ["/api/sns/web/v1/search/notes", "search"],
  ["/api/sns/web/v1/feed", "feed"],
  ["/api/sns/web/v2/comment/page", "comments"],
]);
const out = { signed_in: null, blocked: false, requests: 0, search: [], feed: null, comments: [] };
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const posts = new Map();
const beforePush = new Set();
const earlyPages = new Map();
const pending = new Map();
const comments = new Map();
const down = new Map();
let complete = false;
let sorted = false;
let generalTag;
let pushedNote = false;
let last = 0;

function site(url) {
  return url.protocol === "https:" && /(^|\.)(rednote|xiaohongshu)\.com$/.test(url.hostname);
}

// The document the script types into and routes: only the hosts Python accepts, on the default port.
function home(url) {
  return url.protocol === "https:" && INPUT.hosts.includes(url.host);
}

function postData(request) {
  try {
    return JSON.parse(request.postData);
  } catch {
    return null;
  }
}

function requested(kind, url, post, id) {
  if (kind === "login") return true;
  if (kind === "comments") return INPUT.comments > 0 && url.searchParams.get("note_id") === INPUT.id;
  if (kind === "feed") return pushedNote && !beforePush.has(id) && out.feed?.body.data?.items?.[0]?.note_card?.note_id !== INPUT.id;
  if (!post || post.sorted !== sorted) return false;
  if (out.search.length) return post.tag === out.search[0].tag;
  if (!sorted) return true;
  if (INPUT.tag) return post.tag === INPUT.tag;
  return post.tag && post.tag !== generalTag && post.tag !== "general";
}

function recordFailure(kind, status, body) {
  if (status === 200 && body.code === 0 && body.data?.guest !== true && body.success !== false) return;
  const { code, msg, success } = body;
  (out.failures ??= []).push({ kind, status, body: { code, success, msg: kind === "login" ? undefined : msg,
    data: { guest: body.data?.guest === true } } });
}

// An empty feed, or the asked note's. Another note's feed is not the answer.
function feedAnswered() {
  const items = out.feed?.body.data?.items;
  return Boolean(out.feed) && (!items?.length || items[0]?.note_card?.note_id === INPUT.id);
}

// The server errors that left something unread.
function reportDown() {
  for (const [id, { kind, url, status }] of down) {
    const post = posts.get(id);
    const answered = { login: out.signed_in !== null, feed: feedAnswered(), comments: comments.has(url.searchParams.get("cursor") || ""),
      search: out.search.some(a => a.page === post?.page) }[kind];
    if (!answered && !complete && requested(kind, url, post, id)) recordFailure(kind, status, {});
  }
}

async function collect(page, requestId, { kind, url, status }) {
  let body;
  try {
    const result = await page.cdp("Network.getResponseBody", { requestId });
    body = JSON.parse(result.base64Encoded ? Buffer.from(result.body, "base64").toString() : result.body);
  } catch {}
  if (body?.code === undefined) {
    // Each route also produces a preflight-like response with no readable body. A server
    // error is kept, and counts at the end unless the page asked again and got an answer.
    if (status >= 500) down.set(requestId, { kind, url, status });
    return;
  }
  const post = posts.get(requestId);
  const relevant = requested(kind, url, post, requestId);
  const stop = INPUT.stop_codes.includes(body.code) || body.data?.guest === true;
  if (stop) recordFailure(kind, status, body);
  if (!relevant) return;
  if (kind === "search") {
    const answer = { status, body, tag: post.tag, page: post.page };
    // Page two can finish before page one establishes the selected filter tag.
    if (post.page > 1 && !out.search.length) {
      earlyPages.set(post.tag, answer);
      return;
    }
    if (out.search.some(a => a.page === post.page)) return;
    out.search.push(answer);
    const early = earlyPages.get(post.tag);
    if (early) {
      out.search.push(early);
      earlyPages.clear();
      recordFailure(kind, early.status, early.body);
    }
  }
  if (!stop) recordFailure(kind, status, body);
  if (kind === "login") {
    out.signed_in = body.code === 0 && typeof body.data?.guest === "boolean" ? !body.data.guest : null;
  } else if (kind === "feed") {
    out.feed = { status, body };
  } else if (kind === "comments") {
    comments.set(url.searchParams.get("cursor") || "", { status, body });
  }
}

async function sample(page) {
  const state = await page.evaluate(() => ({
    url: location.href,
    status: performance.getEntriesByType("navigation")[0]?.responseStatus,
    captcha: Boolean(document.querySelector('[id*="captcha"], [class*="captcha"], iframe[src*="captcha"]')),
  }));
  const current = new URL(state.url);
  out.url = current.origin + current.pathname;
  const challenge = /\/website-login\/(error|captcha)/.test(current.pathname);
  if (challenge) out.url += "?error_code=" + encodeURIComponent(current.searchParams.get("error_code") || "unknown");
  out.status = state.status;
  out.blocked ||= challenge || state.captcha || INPUT.refusals.includes(state.status);
  for (const { method, params } of await page.events()) {
    const id = params?.requestId;
    if (method === "Network.requestWillBeSent") {
      if (!params.request?.url) continue;
      const post = postData(params.request);
      // A feed request made before the push, or one that names another note, is not the note asked for.
      if (routes.get(new URL(params.request.url).pathname) === "feed" &&
          (!pushedNote || (post?.source_note_id && post.source_note_id !== INPUT.id))) beforePush.add(id);
      if (typeof post?.keyword === "string" && post.keyword.trim() === INPUT.query?.trim() &&
          Number.isInteger(post.page) &&
          post.page >= 1 && post.page <= INPUT.search_pages) {
        posts.set(id, { sorted, page: post.page, tag: post.filters?.[0]?.tags?.[0] });
      }
    } else if (method === "Network.responseReceived") {
      const { status, url: address } = params.response;
      const url = new URL(address);
      if (!site(url) || (params.type !== "Document" && !url.pathname.startsWith("/api/"))) continue;
      if (INPUT.refusals.includes(status)) {
        out.blocked = true;
        out.status = status;
      }
      const kind = routes.get(url.pathname);
      if (kind) pending.set(id, { kind, status, url });
    } else if (method === "Network.loadingFinished" && pending.has(id)) {
      await collect(page, id, pending.get(id));
      pending.delete(id);
    }
  }
  return !out.blocked && !out.failures && home(current) && state.status === 200;
}

async function wait(page, ready, ms = 10000) {
  const deadline = Date.now() + ms;
  while (await sample(page)) {
    if (ready()) return true;
    if (Date.now() >= deadline) break;
    await sleep(250);
  }
  return false;
}

async function pace(page) {
  const delay = last + INPUT.pace_ms - Date.now();
  if (delay > 0) await sleep(delay);
  return await sample(page) && out.signed_in;
}

function action() {
  last = Date.now();
  out.requests++;
}

async function point(page, selector, label) {
  return page.evaluate(({ selector, label }) => {
    for (const node of document.querySelectorAll(selector)) {
      const { x, y, width, height } = node.getBoundingClientRect();
      if (width && height && (!label || node.innerText.trim().split("\n")[0].trim() === label)) {
        return [x + width / 2, y + height / 2];
      }
    }
    return null;
  }, { selector, label });
}

async function search(page) {
  if (!await pace(page)) return;
  const box = await point(page, "#search-input");
  if (!box) return;
  await page.mouse.click(...box);
  await page.keyboard.type(INPUT.query);
  await sleep(400);
  if (!await sample(page)) return;
  action();
  await page.keyboard.press("Enter");
  const first = () => out.search[0]?.page === 1;
  if (!await wait(page, first)) {
    if (INPUT.sort !== "general") out.search = [];
    return;
  }
  if (INPUT.sort !== "general") {
    generalTag = out.search[0].tag;
    if (!await pace(page)) { out.search = []; return; }
    const filter = await point(page, ".filter");
    if (!filter) { out.search = []; return; }
    await page.mouse.move(...filter);
    await sleep(500);
    const tag = await point(page, ".filter-panel .filters .tags > *", INPUT.label);
    if (!await sample(page) || !tag) { out.search = []; return; }
    out.search = [];
    earlyPages.clear();
    sorted = true;
    action();
    await page.mouse.click(...tag);
    if (!await wait(page, first)) return;
  }
  const data = out.search[0].body.data;
  // A note's ID starts with its publish time. Notes older than --since do not count toward the limit.
  const wanted = row => row?.model_type === "note" &&
    !(typeof row.id === "string" && parseInt(row.id.slice(0, 8), 16) < INPUT.since);
  if (!data?.has_more || !Array.isArray(data.items) ||
      new Set(data.items.filter(wanted).map(row => row.id)).size >= INPUT.limit) {
    complete = true;
    return;
  }
  const second = () => out.search.length === INPUT.search_pages;
  try {
    if (await wait(page, second, 2000) || out.failures || out.blocked) return;
    for (let i = 0; i < 2; i++) {
      if (!await pace(page) || second()) return;
      await page.mouse.move(640, 480);
      action();
      await page.mouse.wheel(0, 4000);
      if (await wait(page, second, 5000) || out.failures || out.blocked) return;
    }
  } catch {
    out.interrupted = true;  // the tab failed: keep the page already read
    return;
  }
  out.stalled = true;
}

async function read(page) {
  if (!await pace(page)) return;
  pushedNote = true;
  const pushed = await page.evaluate(({ id, token }) => {
    const router = document.querySelector("#app")?.__vue_app__?.config.globalProperties.$router;
    if (!router) return false;
    router.push({ path: "/explore/" + id, query: { xsec_token: token, xsec_source: "pc_search" } });
    return true;
  }, { id: INPUT.id, token: INPUT.token });
  if (!pushed) return;
  action();
  if (!await wait(page, feedAnswered)) return;
  if (!out.feed.body.data?.items?.length) return;
  let cursor = "";
  const seen = new Set();
  const ids = new Set();
  while (ids.size < INPUT.comments && out.comments.length < INPUT.comment_pages) {
    if (seen.has(cursor)) return;
    seen.add(cursor);
    if (cursor && !comments.has(cursor)) {
      if (!await pace(page)) return;
      if (!comments.has(cursor)) {
        action();
        await page.evaluate(() => {
          const node = document.querySelector(".note-scroller");
          node?.scrollTo(0, node.scrollHeight);
        });
      }
    }
    if (!comments.has(cursor) && !await wait(page, () => comments.has(cursor))) return;
    const answer = comments.get(cursor);
    out.comments.push(answer);
    const data = answer.body.data;
    if (!data?.has_more || !Array.isArray(data.comments) || !data.cursor) break;
    for (const row of data.comments) if (row?.id) ids.add(row.id);
    cursor = data.cursor;
  }
  complete = true;
}

const task = await taskSpace(INPUT.space);
try {
  const page = task.page("p1");
  await page.cdp("Network.enable");
  action();
  await page.goto("https://www.rednote.com/explore", { timeout: 30000 });
  if (await wait(page, () => out.signed_in !== null) && out.signed_in) {
    out.origin = new URL(out.url).origin;
    if (INPUT.action === "search") await search(page);
    if (INPUT.action === "read") await read(page);
  }
} finally {
  await task.finish({ keep: [] });
}
reportDown();
console.log("RSRC_REDNOTE " + JSON.stringify(out));
