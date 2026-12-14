"""Reading and checking pptt.toml.

pptt.toml is committed to a public repository, so it must never hold a secret.
API keys are read from environment variables whose *names* are configured here.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pptt.repo import CONFIG_NAME

PROVIDERS = ("host", "anthropic", "openai_compatible", "none")
RETENTION_DEFAULTS = ("ask", "retained", "reference_only")
JSON_MODES = ("json_schema", "json_object", "none")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
FALLBACKS = ("default", "none")

# Keys that would hold a secret if present, and values that look like one.
_SECRET_KEYS = re.compile(r"(^|_)(api_?key|key|token|secret|password)$", re.I)
_SECRET_VALUES = re.compile(r"(sk-ant-[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9_-]{20,}|Bearer\s+\S{12,})")
# Keys allowed to end in _key/_token because they name an env var, not a secret.
_ALLOWED_KEY_NAMES = {"api_key_env"}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class LLMSettings:
    provider: str = "host"
    model: str = ""
    base_url: str = ""
    api_key_env: str = ""
    vision: bool = True
    reads_retained_content: bool = True
    json_mode: str = "json_schema"
    effort: str = "medium"
    fallbacks: str = "default"
    timeout_s: float = 120.0
    max_retries: int = 2
    max_tokens: int = 16000

    def describe(self) -> str:
        if self.provider == "host":
            return "host (the agent running pptt answers; in Claude Code, whatever model Claude Code uses)"
        if self.provider == "none":
            return "none (rules only; undecided items are asked of the user)"
        where = f" at {self.base_url}" if self.base_url else ""
        return f"{self.provider}: {self.model or '(no model set)'}{where}"


@dataclass(frozen=True)
class Config:
    root: Path
    retention_default: str = "ask"
    require_cloud_for_reference: bool = True
    hmac_salt: str = "pptt-public-salt"
    sources_path: str = "sources"
    strip_notes: bool = True
    strip_comments: bool = True
    strip_properties: bool = True
    canvas_base_width_px: int = 1920
    llm: LLMSettings = field(default_factory=LLMSettings)
    llm_tasks: dict[str, LLMSettings] = field(default_factory=dict)

    def llm_for(self, task: str) -> LLMSettings:
        return self.llm_tasks.get(task, self.llm)


def find_secrets(data: Any, path: str = "") -> list[str]:
    """Return dotted paths of entries that look like secrets."""
    found: list[str] = []
    if isinstance(data, dict):
        for k, v in data.items():
            p = f"{path}.{k}" if path else str(k)
            if _SECRET_KEYS.search(str(k)) and str(k) not in _ALLOWED_KEY_NAMES and v not in ("", None):
                found.append(p)
            found.extend(find_secrets(v, p))
    elif isinstance(data, list):
        for i, v in enumerate(data):
            found.extend(find_secrets(v, f"{path}[{i}]"))
    elif isinstance(data, str) and _SECRET_VALUES.search(data):
        found.append(path)
    return found


def _choice(value: Any, options: tuple[str, ...], name: str) -> str:
    if value not in options:
        raise ConfigError(f"{name} must be one of {', '.join(options)}; got {value!r}")
    return value


def _llm_from(table: dict[str, Any], base: LLMSettings, where: str) -> LLMSettings:
    known = set(LLMSettings.__dataclass_fields__)
    unknown = set(table) - known - {"tasks"}
    if unknown:
        raise ConfigError(f"Unknown keys in [{where}]: {', '.join(sorted(unknown))}")
    values = {k: v for k, v in table.items() if k in known}
    settings = replace(base, **values)
    _choice(settings.provider, PROVIDERS, f"{where}.provider")
    _choice(settings.json_mode, JSON_MODES, f"{where}.json_mode")
    _choice(settings.effort, EFFORTS, f"{where}.effort")
    _choice(settings.fallbacks, FALLBACKS, f"{where}.fallbacks")
    if settings.provider == "openai_compatible" and not settings.base_url:
        raise ConfigError(f"{where}.base_url is required for provider openai_compatible")
    if settings.provider in ("anthropic", "openai_compatible") and not settings.model:
        raise ConfigError(f"{where}.model is required for provider {settings.provider}")
    if settings.api_key_env and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", settings.api_key_env):
        raise ConfigError(f"{where}.api_key_env must be the NAME of an environment variable")
    return settings


def apply_overrides(cfg: Config, provider: str | None = None, model: str | None = None,
                    base_url: str | None = None, api_key_env: str | None = None) -> Config:
    """Apply one-run overrides from CLI flags, falling back to PPTT_LLM_* environment variables."""
    env = os.environ
    changes = {
        "provider": provider or env.get("PPTT_LLM_PROVIDER"),
        "model": model or env.get("PPTT_LLM_MODEL"),
        "base_url": base_url or env.get("PPTT_LLM_BASE_URL"),
        "api_key_env": api_key_env or env.get("PPTT_LLM_API_KEY_ENV"),
    }
    changes = {k: v for k, v in changes.items() if v}
    if not changes:
        return cfg
    # A one-run override replaces the provider for every task, so drop per-task overrides.
    llm = _llm_from(changes, cfg.llm, "override")
    return replace(cfg, llm=llm, llm_tasks={})


def load(root: Path) -> Config:
    path = root / CONFIG_NAME
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise ConfigError(f"{path} not found") from e
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from e

    secrets = find_secrets(data)
    if secrets:
        raise ConfigError(
            f"{CONFIG_NAME} looks like it contains secrets at: {', '.join(secrets)}. "
            "This file is public. Put keys in environment variables and set `api_key_env` to the variable's name."
        )

    known_tables = {"project", "retention", "reference_only", "sources", "llm"}
    unknown = set(data) - known_tables
    if unknown:
        raise ConfigError(f"Unknown tables in {CONFIG_NAME}: {', '.join(sorted(unknown))}")

    project = data.get("project", {})
    retention = data.get("retention", {})
    reference = data.get("reference_only", {})
    sources = data.get("sources", {})
    llm_table = dict(data.get("llm", {}))
    tasks_table = llm_table.pop("tasks", {})

    llm = _llm_from(llm_table, LLMSettings(), "llm")
    tasks = {name: _llm_from(t, llm, f"llm.tasks.{name}") for name, t in tasks_table.items()}

    return Config(
        root=root,
        retention_default=_choice(retention.get("default", "ask"), RETENTION_DEFAULTS, "retention.default"),
        require_cloud_for_reference=bool(reference.get("require_cloud", True)),
        hmac_salt=str(reference.get("hmac_salt", "pptt-public-salt")),
        sources_path=str(sources.get("path", "sources")),
        strip_notes=bool(sources.get("strip_notes", True)),
        strip_comments=bool(sources.get("strip_comments", True)),
        strip_properties=bool(sources.get("strip_properties", True)),
        canvas_base_width_px=int(project.get("canvas_base_width_px", 1920)),
        llm=llm,
        llm_tasks=tasks,
    )
