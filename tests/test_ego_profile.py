import json
import shutil
import subprocess

from rsrc import ego

STUBS = """
const calls = [];
globalThis.taskSpace = id => { calls.push(["resume", id]); return {}; };
globalThis.createTaskSpace = (name, options) => { calls.push(["create", name, options]); return {}; };
"""


def run(code, tmp_path):
    path = tmp_path / "probe.mjs"
    path.write_text(STUBS + code + '\nawait taskSpace("rsrc tiktok 1-a"); await taskSpace(7);\n'
                    'console.log(JSON.stringify({ calls, input: INPUT }));\n', encoding="utf-8")
    result = subprocess.run([shutil.which("node"), str(path)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_default_profile_leaves_the_script_alone(monkeypatch, tmp_path):
    monkeypatch.delenv(ego.PROFILE_ENV, raising=False)
    code = ego.script({"space": "rsrc tiktok 1-a"}, "")
    assert code.startswith("const INPUT = ")
    assert run(code, tmp_path)["calls"] == [["resume", "rsrc tiktok 1-a"], ["resume", 7]]


def test_named_profile_creates_new_spaces_there(monkeypatch, tmp_path):
    monkeypatch.setenv(ego.PROFILE_ENV, ' Profile "2" ')
    out = run(ego.script({"space": "rsrc tiktok 1-a"}, ""), tmp_path)
    assert out["calls"] == [["create", "rsrc tiktok 1-a", {"profileId": 'Profile "2"'}], ["resume", 7]]
    assert out["input"] == {"space": "rsrc tiktok 1-a"}
