import json
import shutil
import subprocess

from rsrc import cli, ego, proc
from rsrc.channels import ego_page

# Ego's taskSpace(nameOrId, { profileId }) creates a space in that profile only when none has that
# name or ID; otherwise it resumes the space and ignores the profile (ego-browser help, 2026-12-21).
STUBS = """
const calls = [];
globalThis.taskSpace = (nameOrId, options) => { calls.push([nameOrId, options ?? null]); return {}; };
"""


def run(code, tmp_path):
    path = tmp_path / "probe.mjs"
    path.write_text(code.replace("const INPUT", STUBS + "const INPUT", 1) +
                    '\nawait taskSpace(INPUT.space); await taskSpace(INPUT.space); await taskSpace("s-agent");\n'
                    'console.log(JSON.stringify({ calls, input: INPUT }));\n', encoding="utf-8")
    result = subprocess.run([shutil.which("node"), str(path)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_default_profile_leaves_the_script_alone(tmp_path):
    code = ego.script({"space": "rsrc tiktok 1-a"}, "", {})
    assert code.splitlines()[0] == 'const INPUT = {"space": "rsrc tiktok 1-a"};'
    assert run(code, tmp_path)["calls"] == [["rsrc tiktok 1-a", None], ["rsrc tiktok 1-a", None], ["s-agent", None]]


def test_named_profile_goes_with_every_space_call(tmp_path):
    out = run(ego.script({"space": "rsrc tiktok 1-a"}, "", {ego.PROFILE_ENV: ' Profile "2" '}), tmp_path)
    profile = {"profileId": 'Profile "2"'}
    # A reused name (X search pages) and an ID (cleanup) still reach Ego's taskSpace, which resumes them.
    assert out["calls"] == [["rsrc tiktok 1-a", profile], ["rsrc tiktok 1-a", profile], ["s-agent", profile]]
    assert out["input"] == {"space": "rsrc tiktok 1-a"}


def test_context_environment_picks_the_profile(monkeypatch):
    monkeypatch.setenv(ego.PROFILE_ENV, "Process")
    scripts = []

    def runner(argv, timeout):
        scripts.append(argv[3])
        return proc.Result(0, "", 'RSRC_TIKTOK {"requests": 1}')

    ego_page.load(cli.Context(runner=runner, environ={ego.PROFILE_ENV: "Default"}), {}, "TikTok", 1500)
    assert '{ profileId: "Default", ...options }' in scripts[0] and "Process" not in scripts[0]
