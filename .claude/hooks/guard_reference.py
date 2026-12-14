#!/usr/bin/env python3
"""PreToolUse hook: keep Claude from reading reference-only decks.

Reference-only decks sit in inbox/reference/ until `pptt extract` has learned their structure
and deleted them. Their content must never reach the model, so this hook blocks any tool call
that would read, list or search that folder. The only commands allowed to touch the inbox are
pptt's own, which print names and content-free summaries only.

This is a second line of defence: pptt's allow-list is the primary protection. Bash commands
are matched by text, so the rule is deliberately broad: any command mentioning the inbox is
blocked unless it is exactly one allowed pptt invocation.

Exit code 2 blocks the call and shows stderr to Claude.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

PROTECTED = ("inbox/reference",)
ALLOWED_PPTT = re.compile(
    r"^\s*(?:\S*/)?(?:\.venv/bin/)?(?:python3?\s+-m\s+)?pptt"
    r"(?:\s+--llm-[a-z-]+(?:=|\s+)\S+)*"
    r"\s+(?:extract|purge|inbox\s+(?:list|add|remove))\b"
    r"[^;&|`$()<>\n]*$"
)
FILE_TOOLS = {"Read", "Edit", "Write", "MultiEdit", "NotebookEdit"}
SEARCH_TOOLS = {"Grep", "Glob"}


def block(reason: str) -> None:
    print(
        f"Blocked by .claude/hooks/guard_reference.py: {reason}\n"
        "Reference-only decks must never be read by the model. Use `pptt inbox list` for names, "
        "`pptt inbox add <file> --reference` to move an upload in, and `pptt extract` to process them.",
        file=sys.stderr,
    )
    sys.exit(2)


def project_root(data: dict) -> Path:
    root = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    return Path(root).resolve()


def inside(path_str: str, root: Path, cwd: Path, folders: tuple[str, ...]) -> bool:
    p = Path(path_str).expanduser()
    p = (p if p.is_absolute() else cwd / p).resolve()
    for folder in folders:
        target = (root / folder).resolve()
        if p == target or target in p.parents:
            return True
    return False


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return  # not a tool call we understand; let Claude Code decide
    tool = data.get("tool_name", "")
    tin = data.get("tool_input") or {}
    root = project_root(data)
    cwd = Path(data.get("cwd") or root).resolve()

    if tool in FILE_TOOLS:
        path = tin.get("file_path") or tin.get("notebook_path") or ""
        if path and inside(path, root, cwd, PROTECTED):
            block(f"{tool} on {path}")
        return

    if tool in SEARCH_TOOLS:
        path = tin.get("path") or ""
        if path and inside(path, root, cwd, ("inbox",)):
            block(f"{tool} inside the inbox")
        text = " ".join(str(tin.get(k, "")) for k in ("pattern", "glob", "path"))
        if "inbox" in text:
            block(f"{tool} pattern mentions the inbox")
        return

    if tool == "Bash":
        command = str(tin.get("command", ""))
        if "inbox" in command and not ALLOWED_PPTT.match(command):
            block("shell command mentions the inbox and is not an allowed pptt command")
        return


if __name__ == "__main__":
    main()
