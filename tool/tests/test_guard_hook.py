"""The Claude Code PreToolUse hook that keeps the model away from reference-only decks."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from conftest import REPO_ROOT

HOOK = REPO_ROOT / ".claude" / "hooks" / "guard_reference.py"


def run_hook(tool: str, tool_input: dict, cwd=REPO_ROOT) -> int:
    data = {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd)}
    env = {"CLAUDE_PROJECT_DIR": str(REPO_ROOT), "PATH": "/usr/bin:/bin"}
    r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(data), capture_output=True, text=True, env=env)
    return r.returncode


REF = "inbox/reference/client.pptx"


@pytest.mark.parametrize("tool,tin", [
    ("Read", {"file_path": f"{REPO_ROOT}/{REF}"}),
    ("Read", {"file_path": REF}),
    ("Read", {"file_path": "templates/../inbox/reference/client.pptx"}),
    ("Edit", {"file_path": REF, "old_string": "a", "new_string": "b"}),
    ("Write", {"file_path": REF, "content": "x"}),
    ("NotebookEdit", {"notebook_path": "inbox/reference/x.ipynb"}),
    ("Glob", {"pattern": "inbox/**/*.pptx"}),
    ("Glob", {"pattern": "*.pptx", "path": "inbox/reference"}),
    ("Grep", {"pattern": "x", "path": "inbox"}),
    ("Grep", {"pattern": "x", "glob": "inbox/**"}),
    ("Bash", {"command": f"cat {REF}"}),
    ("Bash", {"command": "unzip -p inbox/reference/client.pptx ppt/slides/slide1.xml"}),
    ("Bash", {"command": "cd inbox && ls reference"}),
    ("Bash", {"command": "ls inbox/ref*"}),
    ("Bash", {"command": "pptt inbox list; cat inbox/reference/client.pptx"}),
    ("Bash", {"command": "pptt inbox list && strings inbox/reference/client.pptx"}),
    ("Bash", {"command": "pptt extract $(cat inbox/reference/client.pptx)"}),
    ("Bash", {"command": "python3 -c \"open('inbox/reference/client.pptx').read()\""}),
])
def test_blocked(tool, tin):
    assert run_hook(tool, tin) == 2


@pytest.mark.parametrize("tool,tin", [
    ("Read", {"file_path": "PLAN.md"}),
    ("Read", {"file_path": "inbox/retain/ok.pptx"}),
    ("Edit", {"file_path": "pptt.toml", "old_string": "a", "new_string": "b"}),
    ("Glob", {"pattern": "templates/**/*.json"}),
    ("Grep", {"pattern": "label_purpose", "path": "tool"}),
    ("Bash", {"command": "pptt inbox list"}),
    ("Bash", {"command": ".venv/bin/pptt inbox list"}),
    ("Bash", {"command": "pptt inbox add /tmp/upload/client.pptx --reference"}),
    ("Bash", {"command": "pptt --llm-provider none extract --new brand"}),
    ("Bash", {"command": "python -m pptt inbox list"}),
    ("Bash", {"command": "pptt inbox remove client.pptx"}),
    ("Bash", {"command": "git status"}),
    ("Bash", {"command": "pytest tool/tests -q"}),
])
def test_allowed(tool, tin):
    assert run_hook(tool, tin) == 0


def test_garbage_input_is_not_blocked():
    r = subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True)
    assert r.returncode == 0


def test_settings_register_the_hook():
    settings = json.loads((REPO_ROOT / ".claude" / "settings.json").read_text())
    hooks = settings["hooks"]["PreToolUse"][0]
    for tool in ("Read", "Grep", "Glob", "Bash", "Edit", "Write"):
        assert tool in hooks["matcher"].split("|")
    assert "guard_reference.py" in hooks["hooks"][0]["command"]
    assert "Read(./inbox/reference/**)" in settings["permissions"]["deny"]
