import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../src/rsrc/channels/linkedin_page.js", import.meta.url), "utf8");
const SECTIONS = [["experience", "details/experience/"], ["posts", "recent-activity/all/"]];
const LONG = "text ".repeat(40);

// A fake signed-in tab. `answer(path, looks)` overrides the snapshot of a page on its nth look.
async function run(answer = () => ({}), { sections = SECTIONS, fail } = {}) {
  const visited = [];
  const finished = [];
  let clock = 0;
  let looks = 0;
  let scrolls = 0;
  let output;
  const page = new Proxy({
    async goto(url) {
      visited.push([url, clock]);
      looks = 0;
      if (fail?.(url)) throw new Error("navigation failed");
    },
    async evaluate(fn) {
      if (fn.name !== "snapshot") {
        scrolls += 1;
        return undefined;
      }
      looks += 1;
      const path = new URL(visited.at(-1)[0]).pathname;
      const reply = answer(path, looks);
      if (reply instanceof Error) throw reply;
      return { path, host: "www.linkedin.com", status: 200, text: LONG, notice: null, login: false, ...reply };
    },
  }, { get(target, key) {
    assert.ok(key in target, `the script used page.${String(key)}`); // it may only load, read and scroll
    return target[key];
  } });
  const INPUT = { slug: "ana", sections, refusals: [401, 403, 429, 999], space: "s", pace_ms: 2000, block_markers: [] };
  let error;
  await runInNewContext(`(async () => {${source}\n})()`, {
    INPUT, URL, setTimeout: (done, ms) => { clock += ms; setImmediate(done); },
    taskSpace: async () => ({ page: () => page, finish: async options => finished.push(options) }),
    console: { log: line => { output = line; } },
  }).catch(e => { error = e; });
  assert.equal(finished.length, 1);
  assert.equal(finished[0].keep.length, 0);
  return { out: output && JSON.parse(output.slice("RSRC_LINKEDIN ".length)), visited, scrolls, error };
}

test("reads the profile, then each section, paced", async () => {
  const { out, visited, scrolls } = await run();
  assert.deepEqual(visited.map(([url]) => url.replace("https://www.linkedin.com", "")),
    ["/in/ana/", "/in/ana/details/experience/", "/in/ana/recent-activity/all/"]);
  for (let i = 1; i < visited.length; i++) assert.ok(visited[i][1] - visited[i - 1][1] >= 2000);
  assert.equal(scrolls, 3);
  assert.equal(out.requests, 3);
  assert.ok(out.pages.every(page => page.ready && !page.wall));
});

for (const [name, wall] of Object.entries({
  checkpoint: { path: "/checkpoint/challenge/" }, authwall: { path: "/authwall" }, refusal: { status: 999 },
  "limit notice": { notice: "commercial use limit" }, "sign-in dialog": { login: true },
})) {
  test(`${name} on the profile stops the run`, async () => {
    const { out, visited } = await run(() => wall);
    assert.equal(visited.length, 1);
    assert.ok(out.pages[0].wall && !out.pages[0].ready);
  });
}

test("a wall that appears during the pause stops before the next page", async () => {
  const { out, visited } = await run((path, looks) => looks > 2 ? { path: "/checkpoint/challenge/" } : {});
  assert.equal(visited.length, 1);
  assert.ok(out.pages.at(-1).wall);
});

test("a checkpoint that replaces the page during a read is still seen", async () => {
  for (const at of ["details", "recent"]) {
    const { out } = await run((path, looks) => {
      if (!path.includes(at) || looks < 3) return {};
      if (looks < 6) return new Error("Execution context was destroyed");
      return { path: "/checkpoint/challenge/" };
    });
    assert.ok(out.pages.at(-1).wall, at);
  }
});

test("a wall while scrolling posts is reported", async () => {
  const { out } = await run((path, looks) => path.includes("recent") && looks > 3 ? { notice: "unusual activity" } : {});
  assert.ok(out.pages.at(-1).wall && !out.pages.at(-1).ready);
});

test("a missing profile stops, and a section that never opens is not ready", async () => {
  const missing = await run(() => ({ path: "/404/" }));
  assert.equal(missing.visited.length, 1);
  assert.ok(!missing.out.pages[0].ready);
  const stale = await run(path => path.includes("details") ? { path: "/in/ana/" } : {},
    { fail: url => url.includes("details") });
  assert.deepEqual(stale.out.pages.map(page => page.ready), [true, false]);
  assert.equal(stale.visited.length, 2);
});

test("an old handle's sections are read under the new one", async () => {
  const { visited } = await run(path => path === "/in/ana/" ? { path: "/in/ana-new/" } : {});
  assert.ok(visited[1][0].endsWith("/in/ana-new/details/experience/"));
});

test("a page that cannot be read at all is an error, and the tab still closes", async () => {
  const { out, error } = await run(() => new Error("Not allowed"));
  assert.match(String(error), /Not allowed/);
  assert.equal(out, undefined);
});
