"""Running judgement tasks on whichever LLM pptt.toml configures.

    result = run_task(cfg, "label_purpose", payload, Origin.REFERENCE)
    if result.status == "ok": ...           # use result.data
    elif result.status == "pending": ...    # host provider: the agent must answer, then re-run
    else: ...                               # unavailable: fall back to rules / ask the user

Every request passes the privacy check before any provider sees it.
"""

from __future__ import annotations

from pptt import repo
from pptt.config import Config, LLMSettings
from pptt.llm.base import Image, Provider, TaskRequest, TaskResult
from pptt.llm.providers.anthropic_provider import AnthropicProvider
from pptt.llm.providers.host import HostProvider
from pptt.llm.providers.none import NoneProvider
from pptt.llm.providers.openai_compatible import OpenAICompatibleProvider
from pptt.llm.tasks import TASKS, Task
from pptt.privacy import Origin, check_payload

__all__ = ["Image", "Origin", "TaskResult", "make_provider", "run_task", "TASKS", "Task"]


def make_provider(cfg: Config, settings: LLMSettings) -> Provider:
    if settings.provider == "host":
        return HostProvider(settings, repo.state_dir(cfg.root))
    if settings.provider == "anthropic":
        return AnthropicProvider(settings)
    if settings.provider == "openai_compatible":
        return OpenAICompatibleProvider(settings)
    return NoneProvider(settings)


def run_task(cfg: Config, task_name: str, payload: dict, origin: Origin,
             images: list[Image] | None = None, provider: Provider | None = None) -> TaskResult:
    task = TASKS[task_name]
    settings = cfg.llm_for(task_name)
    images = list(images or [])
    # Raises PrivacyViolation; never caught here, so a bad payload stops the command.
    check_payload(repo.schema_dir(cfg.root), origin, payload, images, settings.reads_retained_content)
    if task.needs_vision and not settings.vision:
        return TaskResult("unavailable", provider=settings.provider, model=settings.model,
                          detail=f"Task {task_name} needs vision but the configured model has vision = false.")
    if task.needs_vision and not images:
        return TaskResult("unavailable", provider=settings.provider, model=settings.model,
                          detail=f"Task {task_name} needs images and none were given.")
    provider = provider or make_provider(cfg, settings)
    return provider.run(TaskRequest(task=task, payload=payload, origin=origin, images=tuple(images)))
