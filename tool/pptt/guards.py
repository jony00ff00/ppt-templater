"""Checks that stop content from reaching the public repository.

Run as `pptt guard precommit` (staged files, from .githooks/pre-commit) and
`pptt guard ci` (every tracked file, in CI). Both read file contents from the git
index, where an LFS-tracked file is stored as a small pointer.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from pptt import schemas
from pptt.config import Config, ConfigError, load
from pptt.privacy import reference_hmac
from pptt.repo import CONFIG_NAME, is_office_file

LFS_POINTER_PREFIX = b"version https://git-lfs.github.com/spec/v1"
_LFS_OID = re.compile(rb"^oid sha256:([0-9a-f]{64})$", re.M)
NEVER_COMMIT_DIRS = ("inbox/", ".pptt/", "out/", "fonts/")
SOURCES_ALLOWED_PLAIN = {".gitkeep", "README.md"}

TEMPLATE_SCHEMAS = {
    "sources.json": "sources",
    "suggestions.json": "suggestions",
    "fit/examples.json": "fit-examples",
    "fit/overrides.json": "fit-examples",
}


@dataclass
class Finding:
    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True).stdout


def staged_files(root: Path) -> list[str]:
    out = _git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
    return [p for p in out.decode().split("\0") if p]


def tracked_files(root: Path) -> list[str]:
    out = _git(root, "ls-files", "-z")
    return [p for p in out.decode().split("\0") if p]


def index_blob(root: Path, path: str) -> bytes:
    return _git(root, "show", f":{path}")


def lfs_oid(blob: bytes) -> str | None:
    if not blob.startswith(LFS_POINTER_PREFIX):
        return None
    m = _LFS_OID.search(blob)
    return m.group(1).decode() if m else None


def _registry(root: Path, paths: list[str], read) -> tuple[dict[str, str], set[str], list[Finding]]:
    """Retained path -> sha256, the set of reference HMACs, and schema findings for template files."""
    retained: dict[str, str] = {}
    reference_hmacs: set[str] = set()
    findings: list[Finding] = []
    sd = root / "schema"
    for p in paths:
        parts = PurePosixPath(p).parts
        if len(parts) < 3 or parts[0] != "templates":
            continue
        rel = "/".join(parts[2:])
        schema = TEMPLATE_SCHEMAS.get(rel)
        if rel.endswith(".json") and parts[2] != "previews":
            try:
                doc = json.loads(read(p))
            except ValueError as e:
                findings.append(Finding(p, f"not valid JSON ({e})"))
                continue
            if schema:
                for err in schemas.errors(sd, schema, doc):
                    findings.append(Finding(p, f"schema {schema}: {err}"))
            if rel == "sources.json" and isinstance(doc, dict):
                for s in doc.get("sources", []):
                    if s.get("retention") == "retained" and "path" in s and "sha256" in s:
                        retained[s["path"]] = s["sha256"]
                    elif s.get("retention") == "reference_only" and "hmac" in s:
                        reference_hmacs.add(s["hmac"])
    findings.extend(_template_irs(root, paths, read))
    return retained, reference_hmacs, findings


def _template_irs(root: Path, paths: list[str], read) -> list[Finding]:
    """Each templates/<slug>/ with a template.json must assemble into a valid template IR."""
    from pptt.extract.writer import AssembleError, assemble
    present = set(paths)
    findings: list[Finding] = []
    for p in paths:
        parts = PurePosixPath(p).parts
        if len(parts) != 3 or parts[0] != "templates" or parts[2] != "template.json":
            continue
        prefix = f"templates/{parts[1]}/"
        try:
            ir = assemble(lambda rel: read(rel) if rel in present else None, prefix)
        except AssembleError as e:
            findings.append(Finding(p, str(e)))
            continue
        for err in schemas.errors(root / "schema", "template-ir", ir):
            findings.append(Finding(p, f"assembled template: schema template-ir: {err}"))
        if ir.get("id") != parts[1]:
            findings.append(Finding(p, f"template id {ir.get('id')!r} does not match its folder {parts[1]!r}"))
    return findings


def check(root: Path, mode: str) -> list[Finding]:
    """mode: 'precommit' (staged files) or 'ci' (all tracked files)."""
    findings: list[Finding] = []
    try:
        cfg: Config | None = load(root)
    except ConfigError as e:
        findings.append(Finding(CONFIG_NAME, str(e)))
        cfg = None
    sources_prefix = ((cfg.sources_path if cfg else "sources").rstrip("/")) + "/"

    paths = staged_files(root) if mode == "precommit" else tracked_files(root)
    # The registry is read from the whole index so a staged deck can match an existing entry.
    all_paths = tracked_files(root) if mode == "precommit" else paths
    all_paths = sorted(set(all_paths) | set(paths))

    def read(p: str) -> bytes:
        return index_blob(root, p)

    retained, reference_hmacs, schema_findings = _registry(root, all_paths, read)
    changed = set(paths)
    changed_folders = {"/".join(PurePosixPath(p).parts[:2]) + "/" for p in changed if p.startswith("templates/")}

    def relevant(f: Finding) -> bool:
        if mode == "ci" or f.path in changed:
            return True
        # An assembled-template finding concerns the whole folder: report it when any file in it changed.
        return f.path.endswith("/template.json") and any(f.path.startswith(d) for d in changed_folders)

    findings.extend(f for f in schema_findings if relevant(f))

    for p in paths:
        if any(p == d.rstrip("/") or p.startswith(d) for d in NEVER_COMMIT_DIRS):
            findings.append(Finding(p, "this folder must never be committed (it is git-ignored for a reason)"))
            continue
        in_sources = p.startswith(sources_prefix)
        if is_office_file(p) and not in_sources:
            findings.append(Finding(p, f"Office files may only be committed under {sources_prefix} as registered retained decks"))
            continue
        if not in_sources:
            continue
        name = PurePosixPath(p).name
        if name in SOURCES_ALLOWED_PLAIN:
            continue
        if not is_office_file(p):
            findings.append(Finding(p, f"only PowerPoint files belong in {sources_prefix}"))
            continue
        blob = read(p)
        oid = lfs_oid(blob)
        if oid is None:
            findings.append(Finding(p, "must be stored with Git LFS (run `pptt init`, then re-add the file)"))
            continue
        if p not in retained:
            findings.append(Finding(p, "not registered as a retained deck in any templates/*/sources.json"))
        elif retained[p] != oid:
            findings.append(Finding(p, "content does not match the sha256 registered in sources.json"))
        if mode == "precommit" and cfg is not None:
            working = root / p
            if working.is_file():
                data = working.read_bytes()
                if not data.startswith(LFS_POINTER_PREFIX) and reference_hmac(data, cfg.hmac_salt) in reference_hmacs:
                    findings.append(Finding(p, "this file was registered as a REFERENCE-ONLY deck and must not be committed"))
    return findings
