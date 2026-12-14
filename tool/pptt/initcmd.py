"""`pptt init`: one-time setup of a checkout (git hooks, Git LFS, inbox folders)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from pptt import inbox, repo


def run(root: Path) -> list[str]:
    done: list[str] = []

    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)

    git("config", "core.hooksPath", ".githooks")
    done.append("git hooks: core.hooksPath = .githooks")

    # Configure the LFS filters for this repo only; the LFS hooks are committed in .githooks.
    r = git("lfs", "install", "--local", "--skip-repo")
    done.append("git lfs: filters configured" if r.returncode == 0
                else f"git lfs: NOT configured ({(r.stderr or r.stdout).strip()}); install git-lfs and re-run")

    inbox.ensure(root)
    repo.state_dir(root).mkdir(exist_ok=True)
    done.append("inbox/retain and inbox/reference ready (git-ignored)")
    return done
