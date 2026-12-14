"""The `none` provider: no LLM. Callers fall back to rules and ask the user."""

from __future__ import annotations

from pptt.llm.base import Provider, TaskRequest, TaskResult


class NoneProvider(Provider):
    name = "none"

    def run(self, request: TaskRequest) -> TaskResult:
        return TaskResult("unavailable", provider=self.name, model="",
                          detail="No LLM configured (llm.provider = \"none\"); using rules and asking the user.")
