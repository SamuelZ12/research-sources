"""Run the LinkedIn page reader on made-up pages in Ego Lite. No LinkedIn request, no account.

    uv run python tests/manual/linkedin_snapshot.py
"""
import json
import sys
from pathlib import Path

from rsrc import checks, proc

SOURCE = Path(__file__).parents[2] / "src/rsrc/channels/linkedin_page.js"
LONG = "<p>" + "I write about unusual activity; sign in to view. " * 30 + "</p>"
ANN = "<section><h2>Ann</h2></section>"
CASES = [
    ("member text is not a stop", f"<main><section><h2>Ann</h2>{LONG}</section></main>", False),
    ("a short post is not a stop", "<main><section><h2>All activity</h2><div role=listitem><h2>Feed post</h2>"
                                   "Excited to join LinkedIn, unusual activity ahead</div></section></main>", False),
    ("an empty section is not a stop", "<main><section>Education<br>Nothing to see for now</section></main>", False),
    ("a use limit", "<main><h1>Try again later</h1><p>You've reached the commercial use limit.</p></main>", True),
    ("a use limit in a section", "<main><section><h1>Try again later</h1><p>You've reached the commercial use limit.</p></section></main>", True),
    ("a post outside a section is not a stop", "<main><div role=listitem><h2>Feed post</h2>Excited to join LinkedIn</div></main>", False),
    ("a short About is not a stop", "<main><section><h2>Ann</h2><p>Contact info</p></section><section><h2>About</h2>"
                                    "Why I decided to join LinkedIn</section></main>", False),
    ("a challenge title", f"<title>Security Verification</title><main>{ANN}</main>", True),
    ("an access-denied heading", "<main><section><h1>Access denied</h1></section></main>", True),
    ("a sign-in dialog", f"<main><section><h2>Ann</h2>{LONG}</section></main><div role=dialog>Sign in to view this profile</div>", True),
    ("a password form", f"<main>{ANN}</main><input type=password>", True),
    ("nested cards and posts", "<main><section><section><h2>Ann</h2><button>Pending</button></section><section><h2>About</h2>x</section>"
                               "</section><div role=listitem><div role=listitem><h2>Feed post</h2>One</div>Beside</div><div role=listitem>Ad</div></main>", False),
]
SCRIPT = """
const task = await taskSpace("rsrc linkedin snapshot test");
try {
  const page = task.page("p1");
  await page.goto("https://example.com");
  for (const [name, html, stop] of CASES) {
    await page.evaluate(html => { document.title = "Ann | LinkedIn"; document.body.innerHTML = html;
      const title = document.body.querySelector("title"); if (title) document.title = title.textContent; }, html);
    const at = await page.evaluate(snapshot, INPUT.block_markers);
    const shape = !name.startsWith("nested") || (at.top.startsWith("Ann") && !at.top.includes("About") &&
      at.buttons[0] === "Pending" && at.posts.length === 1 && !at.posts[0].includes("Beside"));
    console.log("CASE " + (walled(at) === stop && shape ? "ok" : "FAILED") + " " + name);
  }
} finally {
  await task.finish({ keep: [] });
}
"""

source = SOURCE.read_text(encoding="utf-8")
inputs = {"refusals": [401, 403, 429, 999], "block_markers": list(checks.BLOCK_MARKERS)}
code = f"const INPUT = {json.dumps(inputs)};\nconst CASES = {json.dumps(CASES)};\n" + source[:source.index("const task =")] + SCRIPT
result = proc.run(["ego-browser", "nodejs", "-e", code], 60)
rows = [line for line in (result.stdout + "\n" + result.stderr).splitlines() if line.startswith("CASE ")]
print("\n".join(rows) or result.stderr)
sys.exit(0 if result.code == 0 and len(rows) == len(CASES) and all(row.startswith("CASE ok") for row in rows) else 1)
