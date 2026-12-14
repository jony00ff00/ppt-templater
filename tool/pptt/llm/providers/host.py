"""The `host` provider: the agent running pptt (normally Claude in Claude Code) answers.

pptt cannot call back into the agent, so this works in two steps:

1. A command that needs a judgement writes the question to `.pptt/llm/pending/<id>/task.json`
   (plus any images next to it) and reports it as pending.
2. The agent reads the pending task (`pptt llm pending`), answers with `pptt llm answer <id>`,
   and re-runs the command. The answer is validated and cached under `.pptt/llm/answers/`,
   keyed by the question, so the same question is never asked twice.
"""

from __future__ import annotations

import json
from pathlib import Path

from pptt.config import LLMSettings
from pptt.llm.base import Provider, TaskRequest, TaskResult, schema_errors

EXT = {"image/png": ".png", "image/jpeg": ".jpg"}


class HostProvider(Provider):
    name = "host"

    def __init__(self, settings: LLMSettings, state_dir: Path):
        super().__init__(settings)
        self.base = state_dir / "llm"
        self.pending = self.base / "pending"
        self.answers = self.base / "answers"

    def run(self, request: TaskRequest) -> TaskResult:
        key = request.key()
        answer_file = self.answers / f"{key}.json"
        if answer_file.exists():
            data = json.loads(answer_file.read_text(encoding="utf-8"))
            errs = schema_errors(request.task, data)
            if not errs:
                return TaskResult("ok", data=data, provider=self.name, model="host", attempts=1)
            answer_file.unlink()  # stale or invalid: ask again
        task_dir = self.pending / key
        task_dir.mkdir(parents=True, exist_ok=True)
        image_files = []
        for i, img in enumerate(request.images):
            p = task_dir / f"image-{i}{EXT.get(img.media_type, '.bin')}"
            p.write_bytes(img.data)
            image_files.append({"file": p.name, "label": img.label})
        doc = {
            "id": key,
            "task": request.task.name,
            "summary": request.task.summary,
            "instructions": request.task.system,
            "input": request.payload,
            "images": image_files,
            "output_schema": request.task.output_schema,
            "answer_with": f"pptt llm answer {key} '<json>'   (or: pptt llm answer {key} --file answer.json)",
        }
        (task_dir / "task.json").write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return TaskResult("pending", provider=self.name, model="host", pending_file=str(task_dir / "task.json"),
                          detail=f"Waiting for the agent to answer task {key}.")

    # ---- used by `pptt llm pending|answer` ----

    def list_pending(self) -> list[dict]:
        out = []
        if self.pending.is_dir():
            for task_file in sorted(self.pending.glob("*/task.json")):
                out.append(json.loads(task_file.read_text(encoding="utf-8")))
        return out

    def answer(self, key: str, data: object, task_schema_check) -> list[str]:
        """Validate and store an answer; returns schema errors (empty when stored)."""
        errs = task_schema_check(data)
        if errs:
            return errs
        self.answers.mkdir(parents=True, exist_ok=True)
        (self.answers / f"{key}.json").write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        task_dir = self.pending / key
        if task_dir.is_dir():
            for f in task_dir.iterdir():
                f.unlink()
            task_dir.rmdir()
        return []
