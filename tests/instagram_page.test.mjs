import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../src/rsrc/channels/instagram_page.js", import.meta.url), "utf8");
const states = JSON.parse(readFileSync(new URL("./fixtures/instagram_fastdl.json", import.meta.url)));
const url = "https://www.instagram.com/reel/Recorded/";

async function run(state, { navigationError, waitError, landingChallenge, landingError, interstitial, apiStatus,
  hiddenPlaceholder, hiddenResults, missingButton, events: expected = ["fill", "submit", "finish", "print"] } = {}) {
  const events = [];
  let output;
  let submitted = false;
  let loading = hiddenPlaceholder;
  const visible = { getClientRects: () => [{}], visibility: "visible" };
  const document = {
    get title() { return submitted && interstitial ? "Just a moment..." : "FastDL"; },
    querySelectorAll(selector) {
      if (selector.startsWith("a[")) {
        const shown = hiddenResults ? { getClientRects: () => [], visibility: "hidden" } : visible;
        return submitted && !loading ? state.links.map(href => ({ ...shown, href })) : [];
      }
      if (selector === ".error-message__text") {
        const message = submitted ? state.message : landingError;
        return message ? [{ ...visible, innerText: message }] : [];
      }
      if (selector.includes(".turnstile-component")) {
        if (landingChallenge || (submitted && state.blocked)) return [visible];
        if (loading) return [{ ...visible, visibility: "hidden" }];
      }
      if (selector === ".search-form button") {
        if (missingButton) return [];
        return [{ innerText: "Paste", click() {} },
          { innerText: "Download", click() { submitted = true; events.push("submit"); } }];
      }
      return [];
    },
  };
  const page = {
    async goto(address) {
      assert.equal(address, "https://fastdl.app/en");
      if (navigationError) throw navigationError;
    },
    async waitForSelector() {},
    async fill(selector, value) {
      assert.equal(selector, 'input[placeholder="Insert instagram link here"]');
      assert.equal(value, url);
      events.push("fill");
    },
    async evaluate(fn, arg) { return fn(arg); },
    async waitForFunction(fn, arg) {
      if (waitError) throw waitError;
      if (loading) {
        assert.equal(fn(arg), null);
        loading = false;
      }
      if (!fn(arg)) throw new Error("wait timed out");
    },
  };
  const task = {
    page: () => page,
    async finish(options) {
      assert.equal(options.keep.length, 0);
      events.push("finish");
    },
  };
  const work = runInNewContext(`(async () => { ${source} })()`, {
    document,
    getComputedStyle: node => ({ visibility: node.visibility }),
    performance: { getEntriesByType(type) {
      if (type === "navigation") return [{ responseStatus: state.status }];
      if (submitted && apiStatus) return [{ name: "https://api-wh.fastdl.app/test", responseStatus: apiStatus }];
      return [];
    } },
    INPUT: { url, space: "test", block_markers: ["just a moment..."] },
    taskSpace: () => task,
    console: { log(line) {
      assert.ok(line.startsWith("RSRC_INSTAGRAM "));
      events.push("print");
      output = JSON.parse(line.slice("RSRC_INSTAGRAM ".length));
    } },
  });
  if (missingButton) {
    await assert.rejects(work, /FastDL search button not found/);
    assert.deepEqual(events, expected);
    assert.equal(output, undefined);
    return;
  }
  const failure = navigationError || waitError;
  if (failure && !failure.message.includes("timed out")) {
    await assert.rejects(work, failure);
    assert.equal(events.at(-1), "finish");
    assert.equal(output, undefined);
  } else {
    await work;
    assert.deepEqual(events, expected);
  }
  return output;
}

test("returns photo links and closes the task space", async () => {
  assert.deepEqual(await run(states.photo, { hiddenPlaceholder: true }), states.photo);
});

test("returns links FastDL keeps hidden behind its ad landing page", async () => {
  assert.deepEqual(await run(states.photo, { hiddenResults: true }), states.photo);
});

test("returns an explicit page error or a timed-out lookup", async () => {
  assert.equal((await run(states.private)).message, states.private.message);
  assert.equal((await run(states.empty)).timed_out, true);
});

test("does not submit after a navigation refusal or a visible error on arrival", async () => {
  const events = ["finish", "print"];
  for (const status of [401, 403, 429]) {
    assert.equal((await run({ ...states.empty, status }, { events })).status, status);
  }
  assert.equal((await run(states.empty, { landingChallenge: true, events })).blocked, true);
  const landingError = "Too many requests";
  assert.equal((await run(states.empty, { landingError, events })).message, landingError);
});

test("preserves an API refusal or an interstitial after submission", async () => {
  const refusal = await run(states.empty, { apiStatus: 403 });
  assert.equal(refusal.status, 403);
  assert.equal(refusal.timed_out, undefined);
  const challenge = await run(states.empty, { interstitial: true });
  assert.equal(challenge.blocked, true);
  assert.equal(challenge.timed_out, undefined);
});

test("closes the task space when an Ego action fails", async () => {
  await run(states.empty, { navigationError: new Error("navigation failed") });
  await run(states.empty, { waitError: new Error("evaluation failed") });
});


test("a navigation timeout still closes the task space and reports the timeout", async () => {
  const output = await run(states.empty, { navigationError: new Error("navigation timed out"),
    events: ["finish", "print"] });
  assert.deepEqual(output, { links: [], timed_out: true });
});


test("fails when the Download button is missing", async () => {
  await run(states.empty, { missingButton: true, events: ["fill", "finish"] });
});
