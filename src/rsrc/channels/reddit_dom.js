// Extraction shared by Ego Lite and Google Chrome. Runs in the Reddit document.

function readSearch() {
  const parse = (node) => {
    try { return JSON.parse(node.getAttribute("data-faceplate-tracking-context")); } catch { return null; }
  };
  return [...document.querySelectorAll('[data-testid="sdui-post-unit"]')].map((unit) => {
    const scope = unit.closest("search-telemetry-tracker") || unit;
    const contexts = [scope, ...scope.querySelectorAll("[data-faceplate-tracking-context]")]
      .map(parse).filter(Boolean);
    const found = contexts.find((c) => c.post && c.post.id);
    // Only the post's own parts: the rest of the context carries viewer settings (safe_search).
    const context = found ? { post: found.post, profile: found.profile || null,
                              subreddit: found.subreddit || null } : null;
    const snippet = contexts.map((c) => c.search && c.search.snippet).find((s) => s) || null;
    const counters = scope.querySelector('[data-testid="search-counter-row"]');
    const counts = counters ? [...counters.querySelectorAll("faceplate-number")].map((n) =>
      [n.getAttribute("number"), (n.nextSibling && n.nextSibling.textContent || "").trim()]) : [];
    const title = scope.querySelector('a[data-testid="post-title"]');
    const time = scope.querySelector("faceplate-timeago");
    return { context, snippet, href: title ? title.getAttribute("href") : null,
             ts: time ? time.getAttribute("ts") : null, counts };
  });
}

function threadReady() {
  const post = document.querySelector("shreddit-post");
  if (post && post.getClientRects().length) return true;
  const navigation = performance.getEntriesByType("navigation")[0];
  return navigation?.responseStatus === 404 &&
    document.querySelector("h1")?.innerText.trim().toLowerCase() === "page not found";
}

function previewReady(markers) {
  const status = performance.getEntriesByType("navigation")[0]?.responseStatus;
  if ([401, 403, 429].includes(status) || document.querySelector("guard-community-modal")) return true;
  const post = document.querySelector("shreddit-post");
  if (post) return true;
  if (/^\/login\/?$/.test(location.pathname) && document.querySelector('form[action$="/account/login"]')) return true;
  if (status === 404 && document.querySelector("h1")?.innerText.trim().toLowerCase() === "page not found") return true;
  const text = (document.title + "\n" + (document.body?.innerText || "").slice(0, 2000)).toLowerCase();
  return markers.some(marker => text.includes(marker));
}

function pageState() {
  return {
    url: location.href, title: document.title,
    page_text: (document.body?.innerText || "").slice(0, 2000),
    status: performance.getEntriesByType("navigation")[0]?.responseStatus,
    search_page: !!document.querySelector("search-results-page-tabs"),
  };
}

function readThread(attrs) {
  const communityGate = document.querySelector('guard-community-modal [slot="title"]');
  if (communityGate) return { community_gate: communityGate.textContent.trim() };
  if (/^\/login\/?$/.test(location.pathname) && document.querySelector('form[action$="/account/login"]')) {
    return { login_wall: true };
  }
  const pick = (node, names) => Object.fromEntries(
    names.filter((n) => node.hasAttribute(n)).map((n) => [n, node.getAttribute(n)]));
  const own = (node, slot, owner) => [...node.querySelectorAll(`[slot="${slot}"]`)]
    .find((s) => s.closest(owner) === node);
  const post = document.querySelector("shreddit-post");
  const nodes = [...document.querySelectorAll("shreddit-comment")];
  const rendered = new Set();
  let pendingRoot = false;
  let skippedPinned = 0;
  const comments = [];
  for (const node of nodes) {
    if (attrs.preview) {
      const id = node.getAttribute("thingid");
      if (id && /^\d+$/.test(node.getAttribute("depth")) && node.getAttribute("postid") === post?.getAttribute("id")) {
        if (rendered.has(id)) continue;
        rendered.add(id);
      }
      if (node.getAttribute("depth") !== "0") continue;
    }
    // Replies are nested inside their parents. Only this comment's badge can pin it.
    const pinned = [...node.querySelectorAll("shreddit-comment-badges[stickied]")]
      .some(badge => badge.closest("shreddit-comment") === node);
    if (attrs.preview && pinned && rendered.has(node.getAttribute("thingid"))) {
      skippedPinned++;
      continue;
    }
    const body = own(node, "comment", "shreddit-comment");
    const text = body ? body.innerText.trim() : null;
    if (attrs.preview) {
      const hidden = node.hasAttribute("collapsed") && node.getAttribute("collapsed") !== "false";
      const tombstone = /^(?:\[(?:removed|deleted)\]|comment (?:removed by moderator|deleted by user))$/i;
      if (hidden || tombstone.test(text || "")) continue;
      if (!text || !node.getAttribute("thingid")) { pendingRoot = true; continue; }
    }
    const comment = { attrs: pick(node, attrs.comment), text };
    if (pinned) comment.pinned = true;
    comments.push(comment);
  }
  if (!post) return { post: null, comments };
  const body = own(post, "text-body", "shreddit-post");
  const record = { attrs: pick(post, attrs.post), text: body ? body.innerText.trim() : null };
  const removal = [...post.querySelectorAll('[slot="post-message-banner"]')].find((banner) =>
    banner.closest("shreddit-post") === post && /\bremoved\b/i.test(banner.innerText));
  if (removal) record.removal_notice = removal.innerText.trim();
  const result = { post: record, comments };
  if (attrs.preview) {
    result.skipped_pinned = skippedPinned;
    const count = record.attrs["comment-count"];
    // The published count includes nested replies. A missing body is not evidence
    // of removal, and an absent "load more" button is not proof of a complete tree.
    result.complete_tree = /^\d+$/.test(count) && rendered.size === Number(count) && !pendingRoot;
    result.comment_sort = document.querySelector('shreddit-sort-dropdown[sort-event="comment-sort"]')
      ?.getAttribute("button-aria-label");
  }
  return result;
}

const UNIT = '[data-testid="sdui-post-unit"]';
// A challenge or login document can return HTTP 200, including after search pagination.
function chromeSnapshot(action, attrs, blockMarkers, rateMarkers) {
  if (location.href === "about:blank" || document.readyState === "loading") return null;
  const state = pageState();
  // Exclude redirect parameters and fragments (for example an OAuth state).
  state.url = location.origin + location.pathname;
  if (!/^https:\/\/(?:[a-z0-9-]+\.)?reddit\.com$/i.test(location.origin)) {
    return { refused: true, unexpected_origin: true };
  }
  state.challenge = /prove your humanity/i.test(state.title) ||
    !!document.querySelector('iframe[src*="captcha"], iframe[title*="captcha" i]');
  const gate = document.querySelector('guard-community-modal [slot="title"]');
  if (gate) state.community_gate = gate.textContent.trim();
  state.login_wall = /^\/login\/?$/.test(location.pathname) &&
    !!document.querySelector('form[action$="/account/login"]');
  if (action === "search") {
    const denied = performance.getEntriesByType("resource").find(r =>
      r.name.startsWith(location.origin + "/svc/shreddit/search/") && [401, 403, 429].includes(r.responseStatus));
    if (denied && ![401, 403, 429].includes(state.status)) state.status = denied.responseStatus;
  }
  const haystack = (state.title + "\n" + state.page_text).toLowerCase();
  const structured = !!document.querySelector(action === "search" ? UNIT : "shreddit-post");
  const marker = [...blockMarkers, ...rateMarkers].find(marker => haystack.includes(marker));
  const missing = !structured && /page not found|nobody on reddit goes by that name/.exec(haystack);
  // Pass the diagnostic phrase rather than unrelated text from the visitor's page.
  state.page_text = marker || missing?.[0] || "";
  state.refused = state.challenge || state.login_wall || !!gate || [401, 403, 429].includes(state.status) ||
    (!structured && !!marker);
  if (state.refused || document.readyState !== "complete") return state;
  if (action === "search") {
    state.posts = readSearch();
    const empty = state.search_page && /(?:no results found|no posts found|we couldn.t find any results)/i
      .test(document.body?.innerText || "");
    state.search_page = !!empty;
    state.ready = !!empty || state.posts.length > 0;
  } else {
    state.ready = threadReady();
    if (state.ready) Object.assign(state, readThread(attrs));
  }
  return state;
}
