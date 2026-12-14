"""`pptt doctor`: check that this machine and repo are ready."""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from pptt import repo, schemas
from pptt.config import ConfigError, apply_overrides, load
from pptt.env import is_cloud_session

OK, WARN, FAIL = "ok", "warn", "FAIL"

CHROMIUM_CANDIDATES = ("chromium", "chromium-browser", "google-chrome", "chrome")


@dataclass
class Check:
    status: str
    name: str
    detail: str


def _run(*cmd: str) -> str | None:
    try:
        return subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def find_soffice() -> str | None:
    return os.environ.get("PPTT_SOFFICE") or shutil.which("soffice") or shutil.which("libreoffice")


def find_chromium() -> str | None:
    env = os.environ.get("PPTT_CHROMIUM")
    if env and Path(env).exists():
        return env
    for name in CHROMIUM_CANDIDATES:
        found = shutil.which(name)
        if found:
            return found
    pw = Path("/opt/pw-browsers")
    if pw.is_dir():
        for p in sorted(pw.glob("chromium*/chrome-linux*/chrome")) + sorted(pw.glob("chromium*")):
            if p.is_file() and os.access(p, os.X_OK):
                return str(p)
    return None


def run(root: Path, ci: bool = False) -> list[Check]:
    checks: list[Check] = []
    add = lambda s, n, d: checks.append(Check(s, n, d))  # noqa: E731

    v = sys.version_info
    add(OK if v >= (3, 11) else FAIL, "python", f"{v.major}.{v.minor}.{v.micro}")

    for mod in ("pptx", "lxml", "jsonschema", "PIL", "httpx", "numpy", "jinja2"):
        try:
            importlib.import_module(mod)
            add(OK, f"module {mod}", "installed")
        except ImportError:
            add(FAIL, f"module {mod}", 'missing: pip install -e "tool[dev]"')

    try:
        cfg = apply_overrides(load(root))
        add(OK, "pptt.toml", "valid, no secrets")
    except ConfigError as e:
        add(FAIL, "pptt.toml", str(e))
        cfg = None

    problems = schemas.all_schemas_valid(repo.schema_dir(root))
    add(OK if not problems else FAIL, "schemas", "all valid" if not problems else "; ".join(problems))

    git = _run("git", "--version")
    add(OK if git else FAIL, "git", git or "not found")
    hooks_path = _run("git", "-C", str(root), "config", "--get", "core.hooksPath")
    if hooks_path == ".githooks":
        add(OK, "git hooks", "core.hooksPath = .githooks")
    else:
        add(OK if ci else WARN, "git hooks", "not installed: run `pptt init`" + (" (not needed in CI)" if ci else ""))
    lfs = _run("git", "lfs", "version")
    add(OK if lfs else (WARN if ci else FAIL), "git lfs", lfs or "not found: install git-lfs")
    lfs_filter = _run("git", "-C", str(root), "config", "--get", "filter.lfs.process")
    if lfs_filter:
        add(OK, "git lfs filter", "configured")
    else:
        add(OK if ci else WARN, "git lfs filter", "not configured: run `pptt init`" + (" (not needed in CI)" if ci else ""))

    soffice = find_soffice()
    if soffice:
        ver = _run(soffice, "--version") or "version unknown"
        add(OK, "LibreOffice", f"{soffice} ({ver.splitlines()[0] if ver else ''})")
    else:
        add(WARN, "LibreOffice", "not found: needed for .ppt conversion and reference renders (M1+)")

    chromium = find_chromium()
    add(OK if chromium else WARN, "Chromium", chromium or "not found: needed for screenshots in `pptt check`; set PPTT_CHROMIUM")
    try:
        importlib.import_module("playwright")
        add(OK, "module playwright", "installed")
    except ImportError:
        add(WARN, "module playwright", 'missing: pip install -e "tool[render]" (screenshots in `pptt check`)')
    pdftoppm = shutil.which("pdftoppm")
    add(OK if pdftoppm else WARN, "pdftoppm", pdftoppm or "not found: install poppler-utils (LibreOffice renders in `pptt check`)")

    cloud = is_cloud_session()
    if cfg is not None:
        if cfg.require_cloud_for_reference:
            add(OK, "reference-only decks", "allowed here (cloud session)" if cloud
                else "NOT allowed here: use a Claude Code cloud session for reference-only decks")
        else:
            add(WARN, "reference-only decks", "require_cloud is off: deleted decks may survive in local backups")

        s = cfg.llm
        add(OK, "LLM provider", s.describe())
        if s.provider == "anthropic":
            try:
                importlib.import_module("anthropic")
                add(OK, "anthropic SDK", "installed")
            except ImportError:
                add(FAIL, "anthropic SDK", 'missing: pip install -e "tool[anthropic]"')
            if s.api_key_env and not os.environ.get(s.api_key_env):
                add(FAIL, "LLM credentials", f"{s.api_key_env} is not set")
        if s.provider == "openai_compatible" and s.api_key_env and not os.environ.get(s.api_key_env):
            add(WARN, "LLM credentials", f"{s.api_key_env} is not set (fine for local servers without auth)")
        for task, ts in sorted(cfg.llm_tasks.items()):
            add(OK, f"LLM for {task}", ts.describe())
    return checks
