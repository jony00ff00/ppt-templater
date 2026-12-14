"""The `openai_compatible` provider: any endpoint speaking the OpenAI chat-completions API.

Covers self-hosted servers (vLLM, Ollama, LM Studio, llama.cpp server) and hosted gateways.
"""

from __future__ import annotations

import json
import os

import httpx

from pptt.config import LLMSettings
from pptt.llm.base import Provider, TaskRequest, TaskResult, parse_json_answer, schema_errors


class OpenAICompatibleProvider(Provider):
    name = "openai_compatible"

    def __init__(self, settings: LLMSettings, client: httpx.Client | None = None):
        super().__init__(settings)
        self._client = client

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.settings.api_key_env:
            key = os.environ.get(self.settings.api_key_env, "")
            if key:
                headers["Authorization"] = f"Bearer {key}"
        return headers

    def _response_format(self, request: TaskRequest) -> dict | None:
        mode = self.settings.json_mode
        if mode == "json_schema":
            return {"type": "json_schema", "json_schema": {
                "name": request.task.name, "schema": request.task.output_schema, "strict": True}}
        if mode == "json_object":
            return {"type": "json_object"}
        return None

    def _user_content(self, request: TaskRequest) -> object:
        if not request.images:
            return request.user_text()
        parts: list[dict] = []
        for img in request.images:
            if img.label:
                parts.append({"type": "text", "text": f"Image: {img.label}"})
            parts.append({"type": "image_url", "image_url": {"url": f"data:{img.media_type};base64,{img.b64()}"}})
        parts.append({"type": "text", "text": request.user_text()})
        return parts

    def run(self, request: TaskRequest) -> TaskResult:
        s = self.settings
        if request.images and not s.vision:
            return TaskResult("unavailable", provider=self.name, model=s.model,
                              detail="The configured model is marked vision = false.")
        url = s.base_url.rstrip("/") + "/chat/completions"
        messages: list[dict] = [
            {"role": "system", "content": request.task.system},
            {"role": "user", "content": self._user_content(request)},
        ]
        body: dict = {"model": s.model, "messages": messages, "max_tokens": s.max_tokens}
        fmt = self._response_format(request)
        if fmt:
            body["response_format"] = fmt

        client = self._client or httpx.Client(timeout=s.timeout_s)
        last = ""
        try:
            for attempt in range(1, s.max_retries + 2):
                try:
                    r = client.post(url, headers=self._headers(), json=body)
                except httpx.HTTPError as e:
                    last = f"request failed: {e}"
                    continue
                if r.status_code >= 400:
                    last = f"HTTP {r.status_code}: {r.text[:300]}"
                    # A server that rejects json_schema often accepts json_object: degrade once.
                    if r.status_code in (400, 422) and body.get("response_format", {}).get("type") == "json_schema":
                        body["response_format"] = {"type": "json_object"}
                    continue
                try:
                    text = r.json()["choices"][0]["message"]["content"] or ""
                    data = parse_json_answer(text)
                except (KeyError, IndexError, ValueError, TypeError) as e:
                    last = f"answer was not valid JSON ({e})"
                    messages = messages[:2] + [{"role": "user", "content": f"Your previous answer was not valid JSON ({e}). Answer again with JSON only."}]
                    body["messages"] = messages
                    continue
                errs = schema_errors(request.task, data)
                if errs:
                    last = "answer did not match the schema: " + "; ".join(errs[:3])
                    body["messages"] = messages[:2] + [
                        {"role": "assistant", "content": json.dumps(data)},
                        {"role": "user", "content": "That answer does not match the schema: " + "; ".join(errs[:5]) + ". Answer again with corrected JSON only."},
                    ]
                    continue
                return TaskResult("ok", data=data, provider=self.name, model=s.model, attempts=attempt)
        finally:
            if self._client is None:
                client.close()
        return TaskResult("unavailable", provider=self.name, model=s.model, detail=last, attempts=s.max_retries + 1)
