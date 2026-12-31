// Run by `ego-browser nodejs -e` with `const INPUT = {...};` prepended by rsrc.channels.tiktok.
// INPUT: {action: "search"|"read"|"check", space, pace_ms, block_markers,
//         url, limit, since, max_pages (search), url, id, comments, comment_page, comment_requests (read)}.
// Loads one TikTok page in its own task space, collects TikTok's own API answers as they came,
// closes the space, and prints one `RSRC_TIKTOK <json>` line. All interpretation happens in Python.

const ORIGIN = "https://www.tiktok.com";
const SEARCH_PATH = "/api/search/item/full/";
const EXPLORE = ORIGIN + "/explore";
const ACCOUNT_URL = "/passport/web/account/info/?aid=1459";
const COMMENTS_URL = (id, cursor) =>
  `/api/comment/list/?aid=1988&aweme_id=${id}&count=${INPUT.comment_page}&cursor=${cursor}`;
// The search page's title holds the query, so a block phrase the query itself contains is not a block.
const QUERY = INPUT.action === "search" ? (new URL(INPUT.url).searchParams.get("q") || "").toLowerCase() : "";
const MARKERS = INPUT.block_markers.filter(marker => !QUERY.includes(marker));
const REFUSALS = [401, 403, 429];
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

// A video page's title holds the caption, so there a block phrase is a block only if the details are gone.
function pageState(markers) {
  const details = document.getElementById("__UNIVERSAL_DATA_FOR_REHYDRATION__")?.textContent.includes('"webapp.video-detail"');
  const title = (document.title || "").toLowerCase();
  const captcha = document.querySelector('#captcha-verify-container, #captcha_container, ' +
    '.captcha_verify_container, .captcha-verify-container, iframe[src*="captcha"]');
  return {
    status: performance.getEntriesByType("navigation")[0]?.responseStatus ?? null,
    blocked: Boolean(captcha) || (!details && markers.some(marker => title.includes(marker))),
  };
}

// A 200 whose body was cut short is no answer (status null); a refusal keeps its status.
// An empty 200 is marked: TikTok sends one in place of an answer it will not give.
async function getJson(url) {
  let status = null, text;
  try {
    const response = await fetch(url, { credentials: "include" });
    status = response.status;
    text = await response.text();
  } catch {
    return { status: status === 200 ? null : status, body: null };
  }
  try {
    return { status, body: JSON.parse(text) };
  } catch {
    return text === "" ? { status, body: null, empty: true } : { status, body: null };
  }
}

// The details TikTok puts in the video page for its own app. /api/item/detail/ answers a request the app
// did not sign with an empty 200 (first seen 2026-12-14). Only this part leaves the page: the rest of
// the JSON describes the viewer.
function videoDetails() {
  try {
    const data = JSON.parse(document.getElementById("__UNIVERSAL_DATA_FOR_REHYDRATION__").textContent);
    return data.__DEFAULT_SCOPE__["webapp.video-detail"] ?? null;
  } catch {
    return null;
  }
}

// Runs in the page: only whether the answer names a user, and its status, come back to Node.
// false needs TikTok's signed-out answer; any other shape is null, which Python reports as unread.
async function accountCheck(url) {
  let status = null, text;
  try {
    const response = await fetch(url, { credentials: "include" });
    status = response.status;
    text = await response.text();
  } catch {
    return { status: status === 200 ? null : status, signed_in: null };
  }
  try {
    const body = JSON.parse(text);
    const data = body && typeof body === "object" ? body.data : null;
    if (status !== 200 || !data || typeof data !== "object") return { status, signed_in: null };
    if (typeof data.username === "string" && data.username) return { status, signed_in: true };
    // A request with no session cookie was answered {"data":{"error_code":13,"name":"session_expired"},"message":"error"} (2026-12-07).
    return { status, signed_in: body.message === "error" && data.name === "session_expired" ? false : null };
  } catch {
    return { status, signed_in: null };
  }
}

const blocked = async page => (await page.evaluate(pageState, MARKERS)).blocked;
const refused = () => out.blocked || REFUSALS.includes(out.status);
const refusal = answer => answer.blocked || REFUSALS.includes(answer.status);
const BLOCKED = { status: null, body: null, blocked: true };

// A success needs at least one status field, and every one present must be 0.
function clean(answer) {
  const body = answer.body;
  if (answer.status !== 200 || !body || typeof body !== "object") return false;
  const codes = ["statusCode", "status_code"].filter(key => key in body).map(key => body[key]);
  return codes.length > 0 && codes.every(code => code === 0);
}

const rows = (body, key) => Array.isArray(body?.[key]) ? body[key].filter(row => row && typeof row === "object") : [];
// The same rows Python turns into items, so a page is fetched only for results still missing.
const usableVideo = item => !item.isAd && typeof item.id === "string" && /^\d{10,25}$/.test(item.id) &&
  typeof item.author?.uniqueId === "string" && item.author.uniqueId !== "";
const usableComment = row => typeof row.cid === "string" && /^\d+$/.test(row.cid) &&
  (row.aweme_id === undefined || row.aweme_id === null || row.aweme_id === INPUT.id);

async function load(page, url) {
  await pace();
  await page.goto(url, { timeout: 30000 });
  Object.assign(out, await page.evaluate(pageState, MARKERS));
}

// The page is sampled again after the check: a captcha that appeared meanwhile stops the command.
async function signIn(page) {
  await pace();
  const answer = await page.evaluate(accountCheck, ACCOUNT_URL);
  out.account_status = answer.status;
  out.signed_in = answer.signed_in;
  if (await blocked(page)) out.blocked = true;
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
  const sent = new Set();
  const order = [];
  let taken = 0;
  let lost = false;
  const isSearch = url => {
    try {
      const parsed = new URL(url);
      return parsed.origin === ORIGIN && parsed.pathname === SEARCH_PATH;
    } catch {
      return false;
    }
  };
  async function drain() {
    for (const event of await page.events()) {
      const params = event.params || {};
      if (event.method === "Network.requestWillBeSent" && isSearch(params.request?.url)) sent.add(params.requestId);
      else if (event.method === "Network.loadingFailed" && sent.has(params.requestId) && !seen.has(params.requestId)) {
        lost ||= !params.canceled;
      } else if (event.method === "Network.responseReceived" && isSearch(params.response?.url)) {
        lost = false;  // a new answer: the page sent the request again
        seen.set(params.requestId, { status: params.response.status, done: false });
        order.push(params.requestId);
      } else if (event.method === "Network.loadingFailed" && seen.get(params.requestId)?.status === 200 &&
                 order.indexOf(params.requestId) >= taken) {
        // Cut off after its headers, so it holds no answer either.
        order.splice(order.indexOf(params.requestId), 1);
        lost ||= !params.canceled;
      } else if (["Network.loadingFinished", "Network.loadingFailed"].includes(event.method) && seen.has(params.requestId)) {
        seen.get(params.requestId).done = true;
      }
    }
  }
  async function body(requestId) {
    try {
      const reply = await page.cdp("Network.getResponseBody", { requestId });
      if (reply.body === "") return { body: null, empty: true };
      return { body: JSON.parse(reply.base64Encoded ? Buffer.from(reply.body, "base64").toString("utf8") : reply.body) };
    } catch {
      return { body: null };
    }
  }
  // The next search answer, or a blocked one when a captcha replaced the results; null if neither came.
  return async function next(timeout) {
    const deadline = Date.now() + timeout;
    for (;;) {
      await drain();
      const id = order[taken];
      const timedOut = Date.now() >= deadline;
      if (id && (seen.get(id).done || timedOut)) {
        taken += 1;
        return { status: seen.get(id).status, ...await body(id), blocked: await blocked(page) };
      }
      if (timedOut && await blocked(page)) return BLOCKED;
      // A request that failed counts only now: the page may have sent it again.
      if (timedOut) return lost ? { status: null, body: null, blocked: false } : null;
      await sleep(250);
    }
  };
}

// The wheel loads the next result page; a jump to the bottom is tried, paced, only when it does not.
const SCROLLS = [
  async page => { await page.mouse.move(640, 480); await page.mouse.wheel(0, 4000); },
  page => page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight)),
];

async function search(page) {
  out.search = [];
  await page.cdp("Network.enable");
  await load(page, INPUT.url);
  if (refused()) return;
  const next = searchAnswers(page);
  let answer = await next(15000);
  if (answer) out.search.push(answer);
  if (answer && refusal(answer)) return;
  await signIn(page);
  if (out.blocked) {
    out.search.push(BLOCKED);
    return;
  }
  const found = () => new Set(out.search.flatMap(a => rows(a.body, "item_list")).filter(usableVideo)
    .filter(v => !(Number.isInteger(v.createTime) && v.createTime < INPUT.since)).map(v => v.id)).size;
  while (out.signed_in && answer && clean(answer) && !answer.blocked && answer.body.has_more &&
         out.search.length < INPUT.max_pages && found() < INPUT.limit) {
    answer = null;
    try {
      for (const scroll of SCROLLS) {
        await pace();
        await scroll(page);
        answer = await next(10000);
        if (answer) break;
      }
    } catch {
      answer = { status: null, body: null, blocked: false };  // the tab failed: keep the pages already read
    }
    if (answer) out.search.push(answer);
    else out.stalled = true;
  }
}

async function read(page) {
  await load(page, INPUT.url);
  if (refused()) return;
  const details = await page.evaluate(videoDetails);
  await signIn(page);
  if (refused() || !out.signed_in) return;
  // Readable details are an answer, whatever status the document came with.
  out.detail = { status: details?.itemInfo?.itemStruct ? 200 : out.status, body: details, blocked: false };
  out.comments = [];
  // The comments need only the ID, so they are read unless TikTok says the video is gone or names another.
  const item = details?.itemInfo?.itemStruct;
  if (["statusCode", "status_code"].some(key => details?.[key]) || (item?.id && item.id !== INPUT.id)) return;
  const cids = new Set();
  const cursors = new Set();
  let cursor = 0;
  while (out.comments.length < INPUT.comment_requests && cids.size < INPUT.comments) {
    cursors.add(cursor);
    const answer = await fetchAnswer(page, COMMENTS_URL(INPUT.id, cursor))
      .catch(() => ({ status: null, body: null, blocked: false }));  // the tab failed: keep what was read
    out.comments.push(answer);
    if (!clean(answer) || answer.blocked || !answer.body.has_more || !Array.isArray(answer.body.comments)) return;
    for (const row of rows(answer.body, "comments")) if (usableComment(row)) cids.add(row.cid);
    cursor = answer.body.cursor;
    if (!Number.isInteger(cursor) || cursors.has(cursor)) return;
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
