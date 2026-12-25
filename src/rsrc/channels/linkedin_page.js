// Run by `ego-browser nodejs -e` with `const INPUT = {...};` prepended by rsrc.channels.linkedin.
// INPUT: {slug, sections: [[name, path], ...], refusals, space, pace_ms, block_markers}.
// Opens one profile and the sections asked for, in the signed-in browser. It only loads pages and
// scrolls: no click, no typing. It stops at the first wall. Python interprets the text.

const WALL_PATH = /^\/(login|uas|authwall|checkpoint|signup)(\/|$)/;
const out = { requests: 0, pages: [] };
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function snapshot(markers) {
  const main = document.querySelector("main");
  const text = (main?.innerText || "").trim();
  const posts = [...new Set([...document.querySelectorAll("main [role=listitem] h2")]
    .filter(e => /^Feed post( number \d+)?$/.test(e.innerText.trim())).map(e => e.closest("[role=listitem]")))];
  const entries = [...document.querySelectorAll('main [componentkey^="entity-collection-item"]')]
    .filter(e => !e.parentElement.closest('[componentkey^="entity-collection-item"]'));
  // Members write posts, jobs and About texts, which can hold any phrase. On a page that has them, LinkedIn's own words
  // are the title, headings and dialogs. A short page without any is read whole.
  const members = posts.length || entries.length || text.length > 600 || /^Contact info$/m.test(text);
  const own = [document.title, ...(members
    ? [...document.querySelectorAll("h1, h2, [role=alert], [role=dialog], [role=alertdialog]")]
      .filter(e => ![...posts, ...entries].some(member => member.contains(e))).map(e => (e.innerText || "").slice(0, 300))
    : [document.body?.innerText || ""])].join("\n");
  const cards = [...document.querySelectorAll("main section")].filter(e => e.querySelector("h1, h2"));
  const top = cards.find(e => !e.contains(cards.find(other => other !== e && e.contains(other)) || null));
  return {
    path: location.pathname,
    host: location.host,
    status: performance.getEntriesByType("navigation")[0]?.responseStatus ?? null,
    title: document.title,
    text,
    // The most telling first: a limit must not be reported as a sign-in.
    notice: /too many requests|commercial use limit/i.exec(own)?.[0] ||
      /unusual activity|security verification|temporarily restricted|let.s do a quick (security )?check|captcha/i.exec(own)?.[0] ||
      markers.find(marker => own.toLowerCase().includes(marker)) || null,
    login: /sign in to (view|continue|see)|join linkedin/i.test(own) ||
      [...document.querySelectorAll("input[type=password]")].some(e => e.offsetParent !== null),
    top: (top?.innerText || "").trim(),
    buttons: [...(top?.querySelectorAll("button, a") || [])].map(e => (e.getAttribute("aria-label") || e.innerText || "").trim()).filter(Boolean),
    cards: cards.map(e => e.innerText.trim()),
    entries: entries.map(e => e.innerText.trim()),
    posts: posts.map(e => e.innerText.trim()),
  };
}

const walled = at => WALL_PATH.test(at.path) || at.login || Boolean(at.notice) || INPUT.refusals.includes(at.status);
const missing = at => at.path.startsWith("/404") || at.status === 404;
const plain = path => {
  try {
    return decodeURIComponent(path).toLowerCase().replace(/\/$/, "");
  } catch {
    return path;
  }
};

// A page being replaced, perhaps by a checkpoint, refuses the read for a moment.
async function look(page) {
  for (let tries = 10; ; tries--) {
    try {
      return await page.evaluate(snapshot, INPUT.block_markers);
    } catch (error) {
      if (tries === 0) throw error;
      await sleep(500);
    }
  }
}

const task = await taskSpace(INPUT.space);
try {
  const page = task.page("p1");
  let home = `/in/${encodeURIComponent(INPUT.slug)}/`;
  for (const [name, path] of [["profile", ""], ...INPUT.sections]) {
    if (name !== "profile") {
      await sleep(INPUT.pace_ms);
      // A checkpoint that appeared late must stop the run, not be navigated away from.
      const late = await look(page);
      if (walled(late)) {
        out.pages.push({ name, ...late, wall: true, ready: false });
        break;
      }
    }
    out.requests += 1;
    await page.goto("https://www.linkedin.com" + home + path, { timeout: 15000 }).catch(() => {});
    const right = at => at.host === "www.linkedin.com" && at.text.length > 0 &&
      (name === "profile" ? /^\/in\/[^/]+\/?$/.test(at.path) : plain(at.path) === plain(home + path));
    let at;
    let last = null;
    let ready = false;
    for (let i = 0; i < 20 && !ready; i++) { // 10 s for the text to stop growing
      await sleep(500);
      at = await look(page);
      if (walled(at) || missing(at)) break;
      ready = right(at) && at.text === last && (at.text.length > 60 || i > 5);
      last = at.text;
    }
    if (name === "posts" && ready) {
      for (let i = 0; i < 3 && !walled(at); i++) {
        await page.evaluate(() => window.scrollBy(0, 2500));
        await sleep(900);
        at = await look(page);
      }
      ready = right(at);
    }
    const wall = walled(at);
    out.pages.push({ name, ...at, wall, ready: ready && !wall });
    if (wall || !ready) break;
    if (name === "profile") home = at.path.replace(/\/?$/, "/"); // an old handle redirects to the new one
  }
} finally {
  await task.finish({ keep: [] });
}
console.log("RSRC_LINKEDIN " + JSON.stringify(out));
