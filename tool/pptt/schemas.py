"""Loading the repo's JSON Schemas and validating documents against them."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

SCHEMA_FILES = {
    "template-ir": "template-ir.schema.json",
    "reference-features": "reference-features.schema.json",
    "llm-reference-payload": "llm-reference-payload.schema.json",
    "sources": "sources.schema.json",
    "suggestions": "suggestions.schema.json",
    "fit-examples": "fit-examples.schema.json",
}


class SchemaError(ValueError):
    def __init__(self, schema: str, errors: list[str]):
        self.schema = schema
        self.errors = errors
        super().__init__(f"{schema}: " + "; ".join(errors[:5]) + (" …" if len(errors) > 5 else ""))


@lru_cache(maxsize=8)
def _load(schema_dir: str) -> tuple[dict[str, dict], Registry]:
    docs: dict[str, dict] = {}
    resources = []
    for key, filename in SCHEMA_FILES.items():
        doc = json.loads((Path(schema_dir) / filename).read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(doc)
        docs[key] = doc
        resources.append((doc["$id"], Resource.from_contents(doc)))
    return docs, Registry().with_resources(resources)


def validator(schema_dir: Path, name: str) -> Draft202012Validator:
    docs, registry = _load(str(schema_dir))
    return Draft202012Validator(docs[name], registry=registry, format_checker=FormatChecker())


def errors(schema_dir: Path, name: str, document: Any) -> list[str]:
    v = validator(schema_dir, name)
    out = []
    for e in sorted(v.iter_errors(document), key=lambda e: list(e.absolute_path)):
        where = "/".join(str(p) for p in e.absolute_path) or "(root)"
        out.append(f"{where}: {e.message}")
    return out


def check(schema_dir: Path, name: str, document: Any) -> None:
    errs = errors(schema_dir, name, document)
    if errs:
        raise SchemaError(name, errs)


def all_schemas_valid(schema_dir: Path) -> list[str]:
    """Return problems with the schema files themselves (empty list if fine)."""
    try:
        _load.cache_clear()
        _load(str(schema_dir))
    except Exception as e:  # noqa: BLE001 - reported to the user as-is
        return [str(e)]
    return []
