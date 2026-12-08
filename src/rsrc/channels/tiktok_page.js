// Run by `ego-browser nodejs -e` with `const INPUT = {...};` prepended by rsrc.channels.tiktok.
// INPUT: {action: "search"|"read"|"check", space, pace_ms, block_markers,
//         url, limit, max_pages (search), id, comments, comment_requests (read)}.
// Loads one TikTok page in its own task space, collects TikTok's own API answers as they came,
// closes the space, and prints one `RSRC_TIKTOK <json>` line. All interpretation happens in Python.

const SEARCH_PATH = "/api/search/item/full/";
const EXPLORE = "https://www.tiktok.com/explore";
const out = { status: null, blocked: false, signed_in: null, account_status: null, requests: 0 };
let last = null;

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

// Every page load, scroll and in-page request starts at least `pace_ms` after the one before.
async function pace() {
  const wait = last === null ? 0 : last + INPUT.pace_ms - Date.now();
  if (wait > 0) await sleep(wait);
  last = Date.now();
  out.requests += 1;
}

function pageState(markers) {
  const title = (document.title || "").toLowerCase();
  const captcha = document.querySelector('#captcha-verify-container, #captcha_container, ' +
    '.captcha_verify_container, .captcha-verify-container, iframe[src*="captcha"]');
  return {
    status: performance.getEntriesByType("navigation")[0]?.responseStatus ?? null,
    blocked: Boolean(captcha) || markers.some(marker => title.includes(marker)),
  };
}

async function getJson(url) {
  try {
    const response = await fetch(url, { credentials: "include" });
    const text = await response.text();
    let body = null;
    try { body = JSON.parse(text); } catch { body = null; }
    return { status: response.status, body };
  } catch {
    return { status: null, body: null };
  }
}

const blocked = async page => (await page.evaluate(pageState, INPUT.block_markers)).blocked;
const refused = () => out.blocked || [401, 403, 429].includes(out.status);
const clean = answer => answer.status === 200 && answer.body !== null && typeof answer.body === "object" &&
  (answer.body.statusCode || answer.body.status_code || 0) === 0;

async function load(page, url) {
  await pace();
  await page.goto(url, { timeout: 30000 });
  Object.assign(out, await page.evaluate(pageState, INPUT.block_markers));
}

// Only whether the account answer names a user leaves the page: never the user.
async function signIn(page) {
  await pace();
  const answer = await page.evaluate(getJson, "/passport/web/account/info/?aid=1459");
  out.account_status = answer.status;
  out.signed_in = answer.status === 200 && answer.body ? Boolean(answer.body.data?.username) : null;
}

async function fetchAnswer(page, url) {
  await pace();
  const answer = await page.evaluate(getJson, url);
  answer.blocked = await blocked(page);
  return answer;
}

// The search page signs its own requests; a bare fetch of the route comes back empty. So the
// answers are read from the page's network events, which `page.events()` hands over and clears.
function searchAnswers(page) {
  const seen = new Map();
  const order = [];
  let taken = 0;
  const isSearch = url => { try { return new URL(url).pathname === SEARCH_PATH; } catch { return false; } };
  async function drain() {
    for (const event of await page.events()) {
      const params = event.params || {};
      if (event.method === "Network.responseReceived" && isSearch(params.response?.url)) {
        seen.set(params.requestId, { status: params.response.status, done: false });
        order.push(params.requestId);
      } else if (["Network.loadingFinished", "Network.loadingFailed"].includes(event.method) && seen.has(params.requestId)) {
        seen.get(params.requestId).done = true;
      }
    }
  }
  async function body(requestId) {
    try {
      const reply = await page.cdp("Network.getResponseBody", { requestId });
      return JSON.parse(reply.base64Encoded ? Buffer.from(reply.body, "base64").toString("utf8") : reply.body);
    } catch {
      return null;
    }
  }
  return async function next(timeout) {
    const deadline = Date.now() + timeout;
    for (;;) {
      await drain();
      const id = order[taken];
      const timedOut = Date.now() >= deadline;
      if (id && (seen.get(id).done || timedOut)) {
        taken += 1;
        return { status: seen.get(id).status, body: await body(id), blocked: await blocked(page) };
      }
      if (timedOut) return null;
      await sleep(250);
    }
  };
}

async function search(page) {
  out.search = [];
  await page.cdp("Network.enable");
  await load(page, INPUT.url);
  if (refused()) return;
  const next = searchAnswers(page);
  let answer = await next(15000);
  if (answer) out.search.push(answer);
  await signIn(page);
  const kept = () => out.search.flatMap(a => a.body?.item_list || []).filter(item => !item.isAd).length;
  while (out.signed_in && answer && clean(answer) && !answer.blocked && answer.body.has_more &&
         out.search.length < INPUT.max_pages && kept() < INPUT.limit) {
    await pace();
    await page.mouse.move(640, 480);
    await page.mouse.wheel(0, 4000);
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
    answer = await next(10000);
    if (!answer) out.stalled = true;
    else out.search.push(answer);
  }
}

async function read(page) {
  await load(page, EXPLORE);
  if (refused()) return;
  await signIn(page);
  if (!out.signed_in) return;
  out.detail = await fetchAnswer(page, `/api/item/detail/?aid=1988&itemId=${INPUT.id}`);
  out.comments = [];
  if (!clean(out.detail) || out.detail.blocked) return;
  let cursor = 0;
  let count = 0;
  while (out.comments.length < INPUT.comment_requests && count < INPUT.comments) {
    const answer = await fetchAnswer(page, `/api/comment/list/?aid=1988&aweme_id=${INPUT.id}&count=20&cursor=${cursor}`);
    out.comments.push(answer);
    if (!clean(answer) || answer.blocked || !answer.body.has_more) return;
    count += (answer.body.comments || []).length;
    cursor = answer.body.cursor;
  }
}

async function check(page) {
  await load(page, EXPLORE);
  if (!refused()) await signIn(page);
}

const task = await taskSpace(INPUT.space);
try {
  await ({ search, read, check })[INPUT.action](task.page("p1"));
} finally {
  await task.finish({ keep: [] });
}
console.log("RSRC_TIKTOK " + JSON.stringify(out));
