"""The `anthropic` provider: pptt calls the Claude API directly through the official SDK.

Install with `pip install -e "tool[anthropic]"`. Credentials: the environment variable named
by `api_key_env` if set; otherwise the SDK's own resolution (ANTHROPIC_API_KEY,
ANTHROPIC_AUTH_TOKEN, or an `ant auth login` profile).
"""

from __future__ import annotations

import json
import os
from typing import Any

from pptt.config import LLMSettings
from pptt.llm.base import Provider, TaskRequest, TaskResult, parse_json_answer, schema_errors

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider(Provider):
    name = "anthropic"

    def __init__(self, settings: LLMSettings, client: Any = None):
        super().__init__(settings)
        self._client = client

    def _make_client(self):
        try:
            import anthropic
        except ImportError as e:  # pragma: no cover - depends on install
            raise RuntimeError('The anthropic provider needs the SDK: pip install -e "tool[anthropic]"') from e
        kwargs: dict[str, Any] = {"timeout": self.settings.timeout_s, "max_retries": self.settings.max_retries}
        if self.settings.api_key_env:
            key = os.environ.get(self.settings.api_key_env)
            if not key:
                raise RuntimeError(f"Environment variable {self.settings.api_key_env} is not set.")
            kwargs["api_key"] = key
        if self.settings.base_url:
            kwargs["base_url"] = self.settings.base_url
        return anthropic.Anthropic(**kwargs)

    def _content(self, request: TaskRequest) -> list[dict]:
        blocks: list[dict] = []
        for img in request.images:
            if img.label:
                blocks.append({"type": "text", "text": f"Image: {img.label}"})
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": img.media_type, "data": img.b64()}})
        blocks.append({"type": "text", "text": request.user_text()})
        return blocks

    def _create(self, client, request: TaskRequest, messages: list[dict], use_fallbacks: bool):
        s = self.settings
        params: dict[str, Any] = {
            "model": s.model,
            "max_tokens": s.max_tokens,
            "system": request.task.system,
            "messages": messages,
            "output_config": {
                "effort": s.effort,
                "format": {"type": "json_schema", "schema": request.task.output_schema},
            },
        }
        if use_fallbacks:
            return client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks=s.fallbacks, **params)
        return client.messages.create(**params)

    def run(self, request: TaskRequest) -> TaskResult:
        s = self.settings
        if request.images and not s.vision:
            return TaskResult("unavailable", provider=self.name, model=s.model,
                              detail="The configured model is marked vision = false.")
        try:
            import anthropic
        except ImportError:
            anthropic = None  # type: ignore[assignment]
        try:
            client = self._client or self._make_client()
        except RuntimeError as e:
            return TaskResult("unavailable", provider=self.name, model=s.model, detail=str(e))

        use_fallbacks = s.fallbacks != "none"
        messages: list[dict] = [{"role": "user", "content": self._content(request)}]
        last = ""
        attempts = 0
        while attempts <= s.max_retries:
            attempts += 1
            try:
                response = self._create(client, request, messages, use_fallbacks)
            except Exception as e:  # noqa: BLE001 - typed handling below
                if anthropic is not None and isinstance(e, anthropic.BadRequestError):
                    if use_fallbacks and "fallback" in str(e).lower():
                        use_fallbacks = False  # model or platform without server-side fallbacks
                        attempts -= 1
                        continue
                    return TaskResult("unavailable", provider=self.name, model=s.model, detail=f"Bad request: {e}")
                if anthropic is not None and isinstance(e, anthropic.AuthenticationError):
                    return TaskResult("unavailable", provider=self.name, model=s.model,
                                      detail="Authentication failed: check the API key or run `ant auth login`.")
                if anthropic is not None and isinstance(e, anthropic.RateLimitError):
                    return TaskResult("unavailable", provider=self.name, model=s.model,
                                      detail="Rate limited after the SDK's retries.")
                if anthropic is not None and isinstance(e, anthropic.APIStatusError):
                    return TaskResult("unavailable", provider=self.name, model=s.model,
                                      detail=f"API error {e.status_code}: {e}")
                if anthropic is not None and isinstance(e, anthropic.APIConnectionError):
                    return TaskResult("unavailable", provider=self.name, model=s.model,
                                      detail=f"Could not reach the API: {e}")
                raise

            if getattr(response, "stop_reason", None) == "refusal":
                return TaskResult("unavailable", provider=self.name, model=getattr(response, "model", s.model),
                                  detail="The model declined this request.")
            text = next((b.text for b in response.content if getattr(b, "type", "") == "text"), "")
            try:
                data = parse_json_answer(text)
            except ValueError as e:
                last = f"answer was not valid JSON ({e})"
                continue
            errs = schema_errors(request.task, data)
            if errs:
                last = "answer did not match the schema: " + "; ".join(errs[:3])
                messages = messages[:1] + [
                    {"role": "assistant", "content": json.dumps(data)},
                    {"role": "user", "content": "That answer does not match the schema: " + "; ".join(errs[:5]) + ". Answer again."},
                ]
                continue
            return TaskResult("ok", data=data, provider=self.name, model=getattr(response, "model", s.model),
                              attempts=attempts)
        return TaskResult("unavailable", provider=self.name, model=s.model, detail=last, attempts=attempts)
