// Ego Lite supplies taskSpace. Only the page's own GraphQL requests carry search results.
const ORIGIN = "https://www.instagram.com";
const GRID = "xdt_fbsearch__top_serp_graphql";
const GRID_UNIT = "XDTTopSerpMediaGridUnit";
const out = { requests: 0 };
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function pace(page) {
  if (out.requests) await sleep(INPUT.pace_ms);
  if (page && !await ready(page)) return false;
  out.requests++;
  return true;
}

async function ready(page) {
  Object.assign(out, await page.evaluate(() => ({
    status: performance.getEntriesByType("navigation")[0]?.responseStatus ?? null,
    path: location.pathname,
    rate_limited: /^\/accounts\/login\/?$/.test(location.pathname) && new URLSearchParams(location.search).has("is_from_rle"),
    signed_in: location.origin === "https://www.instagram.com" && /(?:^|;\s*)ds_user_id=\d+/.test(document.cookie) &&
      !document.querySelector('input[type="password"], input[name="password"], input[autocomplete="current-password"]'),
    blocked: Boolean(document.querySelector('iframe[src*="captcha"]')),
  })));
  return out.signed_in && !out.rate_limited && !out.blocked && (!out.status || out.status === 200) &&
    !/^\/(auth_platform\/recaptcha|challenge|accounts\/login)(?:\/|$)/.test(out.path);
}

async function search(page) {
  const pending = new Map();
  const answers = [];
  out.search = [];
  async function next() {
    let down;
    const deadline = Date.now() + 15000;
    while (Date.now() < deadline && await ready(page)) {
      for (const { method, params } of await page.events()) {
        const { requestId, response } = params;
        if (method === "Network.responseReceived" && response.url.split("?")[0] === ORIGIN + "/api/graphql") {
          if ([401, 403, 429].includes(response.status)) return { status: response.status };
          if (response.status >= 500) down = { status: response.status };
          pending.set(requestId, response.status);
        }
        if (method !== "Network.loadingFinished" || !pending.has(requestId)) continue;
        const status = pending.get(requestId);
        pending.delete(requestId);
        let text;
        try {
          const reply = await page.cdp("Network.getResponseBody", { requestId });
          text = reply.base64Encoded ? Buffer.from(reply.body, "base64").toString("utf8") : reply.body;
          const { data, message } = JSON.parse(text);
          if (["challenge_required", "checkpoint_required", "login_required"].includes(message)) {
            return { status, body: { message } };
          }
          if (!text.includes(GRID)) continue;
          const viewer = data?.xdt_viewer?.user?.id ? { user: { id: true } } : null;
          answers.push({ status, body: { data: { xdt_viewer: viewer, [GRID]: data?.[GRID] } } });
        } catch {
          if (text?.includes(GRID)) answers.push({ status, body: null });
        }
      }
      if (answers.length) return answers.shift();
      await sleep(250);
    }
    // Other requests share the search's address, so a server error counts only when no results came.
    return down;
  }
  const first = await next();
  if (!first) return;
  out.search.push(first);
  const data = first.body?.data;
  const grid = data?.[GRID];
  if (first.status !== 200 || !data?.xdt_viewer || !grid?.page_info?.has_next_page || !Array.isArray(grid.edges)) return;
  const codes = new Set();
  for (const edge of grid.edges) {
    // Results mix post grids with other units (an account that matches the query); only grids hold posts.
    const kind = edge?.node?.__typename;
    if (typeof kind !== "string") return;
    if (kind !== GRID_UNIT) continue;
    const items = edge.node.items;
    if (!Array.isArray(items) || !items.length) return;
    for (const item of items) {
      if (!item?.code) return;
      if (!(item.taken_at < INPUT.since)) codes.add(item.code);
    }
  }
  if (codes.size >= INPUT.limit) return;
  try {
    if (!answers.length) {
      await page.mouse.move(640, 480);
      if (!await pace(page)) return;
      await page.mouse.wheel(0, 4000);
    }
    const second = await next();
    if (second) out.search.push(second);
    else out.stalled = true;
  } catch {
    out.search.push({ status: null, body: null });  // the tab failed: keep the page already read
  }
}

async function media(page, path) {
  if (!await pace(page)) return null;
  const answer = await page.evaluate(async url => {
    const result = { status: null, path: "", body: null };
    try {
      const response = await fetch(url, { mode: "same-origin", headers: {
        "X-IG-App-ID": "936619743392459", "X-Requested-With": "XMLHttpRequest",
      } });
      result.status = response.status;
      const target = new URL(response.url);
      result.path = target.pathname;
      result.rate_limited = /^\/accounts\/login\/?$/.test(target.pathname) && target.searchParams.has("is_from_rle");
      result.body = JSON.parse(await response.text());
    } catch {
      return result;
    }
    return result;
  }, `/api/v1/media/${INPUT.pk}/${path}`);
  if (await ready(page)) return answer;
  if (answer.status === 429 || answer.rate_limited) out.rate_limited = true;
  return null;
}

async function read(page) {
  out.info = await media(page, "info/");
  const item = out.info?.body?.items?.[0];
  if (out.info?.status !== 200 || out.info.body?.status !== "ok" || item?.pk !== INPUT.pk || item.comments_disabled) return;
  out.comments = [];
  const ids = new Set(), cursors = new Set();
  const query = new URLSearchParams({ can_support_threading: "true", permalink_enabled: "false" });
  while (ids.size < INPUT.comments && out.comments.length < 10) {
    const answer = await media(page, `comments/?${query}`);
    if (!answer) return;
    out.comments.push(answer);
    const body = answer.body;
    if (answer.status !== 200 || body?.status !== "ok" || !Array.isArray(body.comments)) return;
    for (const row of body.comments) {
      if (!/^\d+$/.test(row?.pk)) return;
      ids.add(row.pk);
    }
    // Instagram can send has_more_comments: false alongside next_min_id.
    const cursor = body.next_min_id;
    if (!cursor || cursors.has(cursor)) return;
    cursors.add(cursor);
    query.set("min_id", cursor);
  }
  out.capped = ids.size < INPUT.comments;
}

const task = await taskSpace(INPUT.space);
try {
  const page = task.page("p1");
  if (INPUT.action === "search") await page.cdp("Network.enable");
  await pace();
  await page.goto(INPUT.url || ORIGIN + "/", { timeout: 30000 });
  if (await ready(page)) {
    if (INPUT.action === "search") await search(page);
    if (INPUT.action === "read") await read(page);
  }
} finally {
  await task.finish({ keep: [] });
}
const fields = ["requests", "status", "path", "rate_limited", "blocked", "signed_in", "stalled", "capped", "search", "body", "data",
  "xdt_viewer", "user", "id", GRID, "edges", "node", "__typename", "items", "page_info", "has_next_page", "pk", "code",
  "taken_at", "username", "caption", "text", "like_count", "comment_count", "view_count", "play_count",
  "product_type", "media_type", "like_and_view_counts_disabled", "info", "comments", "comments_disabled",
  "created_at", "comment_like_count", "child_comment_count", "media_id", "message"];
console.log("RSRC_INSTAGRAM " + JSON.stringify(out, fields));
