function readState({ markers, wait }) {
  const visible = selector => [...document.querySelectorAll(selector)].filter(node =>
    node.getClientRects().length && getComputedStyle(node).visibility === "visible");
  // Not filtered by visibility: from Bangkok, FastDL's landing experiment keeps the results section
  // hidden behind an ad ("Your content is ready") while the links are already in the page (2026-12-20).
  const links = [...document.querySelectorAll('a[href^="https://media.fastdl.app/get?"]')].map(node => node.href);
  const message = visible(".error-message__text").map(node => node.innerText).join(" ").slice(0, 500);
  const blocked = visible(".captcha-component, .turnstile-component").length > 0 ||
    markers.some(marker => document.title.toLowerCase().includes(marker));
  const refusals = [401, 403, 429];
  const apiRefusal = performance.getEntriesByType("resource")
    .find(entry => entry.name.startsWith("https://api-wh.fastdl.app/") && refusals.includes(entry.responseStatus));
  const status = apiRefusal?.responseStatus || performance.getEntriesByType("navigation")[0]?.responseStatus;
  if (wait && !links.length && !message && !blocked && !refusals.includes(status)) return null;
  return { links, message, blocked, status };
}

const isTimeout = error => /timed?\s*out|timeout/i.test(String(error));

// FastDL overlays its form with a consent dialog and ad iframes that intercept pointer
// events, so page.click refuses the Download button. Submit through the DOM instead.
const submitSearch = page => page.evaluate(() => {
  const button = [...document.querySelectorAll(".search-form button")].find(node => /download/i.test(node.innerText || ""));
  if (!button) return false;
  button.click();
  return true;
});

const task = await taskSpace(INPUT.space);
let state;
try {
  const page = task.page("p1");
  const args = { markers: INPUT.block_markers };
  // The form is usable once the document is parsed; ads and trackers can hold the load event past 15 s.
  await page.goto("https://fastdl.app/en", { timeout: 15000, waitUntil: "domcontentloaded" });
  state = await page.evaluate(readState, args);
  if (!state.message && !state.blocked && ![401, 403, 429].includes(state.status)) {
    const input = 'input[placeholder="Insert instagram link here"]';
    try {
      await page.waitForSelector(input, { state: "visible", timeout: 10000 });
    } catch (error) {
      if (!isTimeout(error)) throw error;
      // A challenge or error can render after the document is parsed: report it, not a timeout.
      const late = await page.evaluate(readState, args);
      if (!late.message && !late.blocked && ![401, 403, 429].includes(late.status)) throw error;
      state = late;
    }
  }
  if (!state.message && !state.blocked && ![401, 403, 429].includes(state.status)) {
    const input = 'input[placeholder="Insert instagram link here"]';
    await page.fill(input, INPUT.url);
    if (!(await submitSearch(page))) throw new Error("FastDL search button not found");
    let timedOut = false;
    try {
      await page.waitForFunction(readState, { ...args, wait: true }, { timeout: 20000 });
    } catch (error) {
      if (!isTimeout(error)) throw error;
      timedOut = true;
    }
    state = await page.evaluate(readState, args);
    if (timedOut) state.timed_out = true;
  }
} catch (error) {
  if (!isTimeout(error)) throw error;
  state = { links: [], timed_out: true };
} finally {
  await task.finish({ keep: [] });
}
console.log("RSRC_INSTAGRAM " + JSON.stringify(state));
