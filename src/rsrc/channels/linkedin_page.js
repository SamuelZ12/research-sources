// Run by `ego-browser nodejs -e` with `const INPUT = {...};` prepended by rsrc.channels.linkedin.
// INPUT: {slug, sections: [[name, path], ...], refusals, space, pace_ms, block_markers}.
// Opens one profile and the sections asked for, in the signed-in browser. It only loads pages and
// scrolls: no click, no typing. It stops at the first wall. Python interprets the text.

const WALL_PATH = /^\/(login|uas|authwall|checkpoint|signup)(\/|$)/;
const out = { requests: 0, pages: [] };
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function snapshot() {
  const main = document.querySelector("main");
  const text = (main?.innerText || "").trim();
  // Post and job text can hold any phrase, so on a full page only headings and dialogs count as LinkedIn's own words.
  const notices = [...document.querySelectorAll("h1, h2, [role=alert], [role=dialog], [role=alertdialog]")];
  const own = text.length > 600 ? notices.map(e => (e.innerText || "").slice(0, 300)).join("\n") : document.body?.innerText || "";
  const cards = [...document.querySelectorAll("main section")].filter(e => e.querySelector("h1, h2"));
  const top = cards.find(e => !e.contains(cards.find(other => other !== e && e.contains(other)) || null));
  const entries = [...document.querySelectorAll('main [componentkey^="entity-collection-item"]')]
    .filter(e => !e.parentElement.closest('[componentkey^="entity-collection-item"]'));
  return {
    path: location.pathname,
    host: location.host,
    status: performance.getEntriesByType("navigation")[0]?.responseStatus ?? null,
    title: document.title,
    text,
    notice: /unusual activity|security verification|temporarily restricted|too many requests|let.s do a quick (security )?check|commercial use limit|verify you are human/i.exec(own)?.[0] || null,
    login: /sign in to (view|continue|see)|join linkedin/i.test(own) ||
      [...document.querySelectorAll("input[type=password]")].some(e => e.offsetParent !== null),
    top: (top?.innerText || "").trim(),
    buttons: [...(top?.querySelectorAll("button, a") || [])].map(e => (e.getAttribute("aria-label") || e.innerText || "").trim()).filter(Boolean),
    cards: cards.map(e => e.innerText.trim()),
    entries: entries.map(e => e.innerText.trim()),
  };
}

const walled = at => WALL_PATH.test(at.path) || at.login || Boolean(at.notice) || INPUT.refusals.includes(at.status);
const plain = path => {
  try {
    return decodeURIComponent(path).toLowerCase().replace(/\/$/, "");
  } catch {
    return path;
  }
};

const task = await taskSpace(INPUT.space);
try {
  const page = task.page("p1");
  let home = `/in/${encodeURIComponent(INPUT.slug)}/`;
  for (const [name, path] of [["profile", ""], ...INPUT.sections]) {
    if (name !== "profile") {
      await sleep(INPUT.pace_ms);
      // A checkpoint that appeared late must stop the run, not be navigated away from.
      const late = await page.evaluate(snapshot);
      if (walled(late)) {
        out.pages.push({ name, ...late, wall: true, ready: false });
        break;
      }
    }
    out.requests += 1;
    await page.goto("https://www.linkedin.com" + home + path, { timeout: 15000 }).catch(() => {});
    const right = at => at.host === "www.linkedin.com" && at.text.length > 0 &&
      (name === "profile" ? /^\/in\/[^/]+\/?$/.test(at.path) : plain(at.path) === plain(home + path));
    let at = null;
    let error;
    let last = null;
    let ready = false;
    for (let i = 0; i < 20 && !ready; i++) { // 10 s for the text to stop growing
      await sleep(500);
      try {
        at = await page.evaluate(snapshot);
      } catch (e) { // the page is being replaced
        error = e;
        continue;
      }
      if (walled(at) || at.path.startsWith("/404")) break;
      ready = right(at) && at.text === last && (at.text.length > 60 || i > 5);
      last = at.text;
    }
    if (!at) throw error;
    if (name === "posts" && ready) {
      for (let i = 0; i < 3 && !walled(at); i++) {
        await page.evaluate(() => window.scrollBy(0, 2500));
        await sleep(900);
        at = await page.evaluate(snapshot);
      }
      ready = right(at);
    }
    const wall = walled(at);
    out.pages.push({ name, ...at, wall, ready: ready && !wall });
    if (wall || !ready && name === "profile") break;
    if (name === "profile") home = at.path.replace(/\/?$/, "/"); // an old handle redirects to the new one
  }
} finally {
  await task.finish({ keep: [] });
}
console.log("RSRC_LINKEDIN " + JSON.stringify(out));
