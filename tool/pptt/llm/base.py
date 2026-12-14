"""Types shared by all LLM providers."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from jsonschema import Draft202012Validator

from pptt.config import LLMSettings
from pptt.llm.tasks import Task
from pptt.privacy import Origin


@dataclass(frozen=True)
class Image:
    media_type: str  # image/png | image/jpeg
    data: bytes
    label: str = ""

    def b64(self) -> str:
        return base64.standard_b64encode(self.data).decode("ascii")


@dataclass(frozen=True)
class TaskRequest:
    task: Task
    payload: dict[str, Any]
    origin: Origin
    images: tuple[Image, ...] = ()

    def key(self) -> str:
        """Stable id: the same question gets the same id (used by the host provider's answer cache)."""
        h = hashlib.sha256()
        h.update(self.task.name.encode())
        h.update(json.dumps(self.payload, sort_keys=True, separators=(",", ":")).encode())
        for img in self.images:
            h.update(hashlib.sha256(img.data).digest())
        return f"{self.task.name}-{h.hexdigest()[:16]}"

    def user_text(self) -> str:
        return (
            "Input (JSON):\n" + json.dumps(self.payload, indent=2, sort_keys=True)
            + "\n\nAnswer with a single JSON object that matches this schema:\n"
            + json.dumps(self.task.output_schema, sort_keys=True)
        )


Status = Literal["ok", "pending", "unavailable"]


@dataclass
class TaskResult:
    status: Status
    data: dict[str, Any] | None = None
    provider: str = ""
    model: str = ""
    detail: str = ""
    pending_file: str = ""
    attempts: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


class ProviderError(RuntimeError):
    pass


def schema_errors(task: Task, data: Any) -> list[str]:
    v = Draft202012Validator(task.output_schema)
    return [f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}" for e in v.iter_errors(data)]


_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.S)


def parse_json_answer(text: str) -> Any:
    """Parse a model's JSON answer, tolerating a surrounding ```json fence."""
    m = _FENCE.match(text)
    if m:
        text = m.group(1)
    return json.loads(text)


class Provider:
    name = "base"

    def __init__(self, settings: LLMSettings):
        self.settings = settings

    def run(self, request: TaskRequest) -> TaskResult:  # pragma: no cover - interface
        raise NotImplementedError
