"""The LLM provider layer: switching providers, validation, fallbacks and privacy."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from pptt.config import LLMSettings, load
from pptt.corpus import CANARIES
from pptt.llm import Image, Origin, make_provider, run_task
from pptt.llm.providers.anthropic_provider import FALLBACK_BETA, AnthropicProvider
from pptt.llm.providers.host import HostProvider
from pptt.llm.tasks import SMOKE_TEST_PAYLOAD, TASKS
from pptt.privacy import PrivacyViolation

GOOD = {"purpose": "comparison", "confidence": 0.9, "reason": "two equal body columns under a title"}


def cfg_with(tmp_repo, **llm):
    cfg = load(tmp_repo)
    return replace(cfg, llm=replace(cfg.llm, **llm), llm_tasks={})


# ---------------------------------------------------------------- host

def test_host_pending_then_answered(tmp_repo):
    cfg = cfg_with(tmp_repo, provider="host")
    r = run_task(cfg, "label_purpose", SMOKE_TEST_PAYLOAD, Origin.REFERENCE)
    assert r.status == "pending"
    task = json.loads(open(r.pending_file).read())
    assert task["task"] == "label_purpose" and task["output_schema"] == TASKS["label_purpose"].output_schema

    host = HostProvider(cfg.llm, tmp_repo / ".pptt")
    from pptt.llm.base import schema_errors
    check = lambda d: schema_errors(TASKS["label_purpose"], d)  # noqa: E731
    assert host.answer(task["id"], {"purpose": "nonsense"}, check)  # rejected
    assert host.answer(task["id"], GOOD, check) == []
    assert host.list_pending() == []

    r2 = run_task(cfg, "label_purpose", SMOKE_TEST_PAYLOAD, Origin.REFERENCE)
    assert r2.status == "ok" and r2.data == GOOD


def test_host_writes_images_for_vision_tasks(tmp_repo):
    cfg = cfg_with(tmp_repo, provider="host")
    imgs = [Image("image/png", b"\x89PNG original", "original"), Image("image/png", b"\x89PNG render", "render")]
    r = run_task(cfg, "review_render", {"layout": "comparison-2col"}, Origin.RETAINED, images=imgs)
    assert r.status == "pending"
    task = json.loads(open(r.pending_file).read())
    assert [i["label"] for i in task["images"]] == ["original", "render"]


# ---------------------------------------------------------------- none

def test_none_provider(tmp_repo):
    r = run_task(cfg_with(tmp_repo, provider="none"), "label_purpose", SMOKE_TEST_PAYLOAD, Origin.REFERENCE)
    assert r.status == "unavailable"


# ---------------------------------------------------------------- privacy happens before any provider

class SpyProvider:
    name = "spy"

    def __init__(self):
        self.calls = 0

    def run(self, request):
        self.calls += 1
        return SimpleNamespace(status="ok")


def test_reference_content_never_reaches_provider(tmp_repo):
    spy = SpyProvider()
    payload = {"kind": "slide", "slide": {"index": 0, "slots": [
        {"role": "title", "box": [0, 0, 1, 0.1], "text": CANARIES["text"]}]}}
    with pytest.raises(PrivacyViolation):
        run_task(cfg_with(tmp_repo), "label_purpose", payload, Origin.REFERENCE, provider=spy)
    assert spy.calls == 0


def test_vision_task_on_non_vision_model(tmp_repo):
    cfg = cfg_with(tmp_repo, provider="host", vision=False)
    r = run_task(cfg, "review_render", {}, Origin.RETAINED, images=[Image("image/png", b"x")])
    assert r.status == "unavailable" and "vision" in r.detail


def test_make_provider_switches(tmp_repo):
    cfg = load(tmp_repo)
    names = {p: make_provider(cfg, LLMSettings(provider=p, model="m", base_url="http://x")).name
             for p in ("host", "anthropic", "openai_compatible", "none")}
    assert names == {"host": "host", "anthropic": "anthropic", "openai_compatible": "openai_compatible", "none": "none"}


# ---------------------------------------------------------------- openai_compatible (real HTTP, local server)

class FakeOpenAI:
    """A tiny chat-completions server that replies from a script."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
                status, content = outer.replies.pop(0)
                payload = json.dumps({"choices": [{"message": {"role": "assistant", "content": content}}]}
                                     if status == 200 else {"error": content}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return f"http://127.0.0.1:{self.server.server_port}/v1"

    def __exit__(self, *exc):
        self.server.shutdown()


def oa_cfg(tmp_repo, url, **kw):
    return cfg_with(tmp_repo, provider="openai_compatible", model="local-model", base_url=url, **kw)


def test_openai_compatible_ok(tmp_repo, monkeypatch):
    monkeypatch.setenv("LOCAL_LLM_KEY", "test-key-123")
    fake = FakeOpenAI([(200, json.dumps(GOOD))])
    with fake as url:
        r = run_task(oa_cfg(tmp_repo, url, api_key_env="LOCAL_LLM_KEY"), "label_purpose", SMOKE_TEST_PAYLOAD, Origin.REFERENCE)
    assert r.status == "ok" and r.data == GOOD and r.model == "local-model"
    req = fake.requests[0]
    assert req["path"] == "/v1/chat/completions"
    assert req["auth"] == "Bearer test-key-123"
    assert req["body"]["response_format"]["type"] == "json_schema"
    assert req["body"]["messages"][0]["role"] == "system"


def test_openai_compatible_fenced_json(tmp_repo):
    with FakeOpenAI([(200, "```json\n" + json.dumps(GOOD) + "\n```")]) as url:
        r = run_task(oa_cfg(tmp_repo, url), "label_purpose", SMOKE_TEST_PAYLOAD, Origin.REFERENCE)
    assert r.status == "ok"


def test_openai_compatible_retries_on_bad_answers(tmp_repo):
    fake = FakeOpenAI([(200, "not json"), (200, json.dumps({"purpose": "made-up"})), (200, json.dumps(GOOD))])
    with fake as url:
        r = run_task(oa_cfg(tmp_repo, url, max_retries=2), "label_purpose", SMOKE_TEST_PAYLOAD, Origin.REFERENCE)
    assert r.status == "ok" and r.attempts == 3
    assert "does not match the schema" in fake.requests[2]["body"]["messages"][-1]["content"]


def test_openai_compatible_degrades_json_schema(tmp_repo):
    fake = FakeOpenAI([(400, "response_format json_schema not supported"), (200, json.dumps(GOOD))])
    with fake as url:
        r = run_task(oa_cfg(tmp_repo, url), "label_purpose", SMOKE_TEST_PAYLOAD, Origin.REFERENCE)
    assert r.status == "ok"
    assert fake.requests[1]["body"]["response_format"] == {"type": "json_object"}


def test_openai_compatible_gives_up(tmp_repo):
    with FakeOpenAI([(200, "nope")] * 3) as url:
        r = run_task(oa_cfg(tmp_repo, url, max_retries=2), "label_purpose", SMOKE_TEST_PAYLOAD, Origin.REFERENCE)
    assert r.status == "unavailable" and "JSON" in r.detail


def test_openai_compatible_sends_images(tmp_repo):
    answer = {"similarity": 0.9, "differences": []}
    fake = FakeOpenAI([(200, json.dumps(answer))])
    with fake as url:
        r = run_task(oa_cfg(tmp_repo, url), "review_render", {"layout": "x"}, Origin.RETAINED,
                     images=[Image("image/png", b"png-bytes", "original")])
    assert r.status == "ok"
    parts = fake.requests[0]["body"]["messages"][1]["content"]
    assert any(p.get("type") == "image_url" and p["image_url"]["url"].startswith("data:image/png;base64,") for p in parts)


# ---------------------------------------------------------------- anthropic (SDK client faked)

class FakeAnthropicClient:
    def __init__(self, replies, beta_error=None):
        self.replies = list(replies)
        self.calls: list[tuple[str, dict]] = []
        self.beta_error = beta_error
        outer = self

        class Messages:
            def __init__(self, kind):
                self.kind = kind

            def create(self, **params):
                outer.calls.append((self.kind, params))
                if self.kind == "beta" and outer.beta_error is not None:
                    err, outer.beta_error = outer.beta_error, None
                    raise err
                text, stop = outer.replies.pop(0)
                return SimpleNamespace(content=[SimpleNamespace(type="thinking", thinking=""),
                                                SimpleNamespace(type="text", text=text)],
                                       stop_reason=stop, model=params["model"])

        self.messages = Messages("std")
        self.beta = SimpleNamespace(messages=Messages("beta"))


def anth(**kw):
    s = LLMSettings(provider="anthropic", model="claude-opus-5-5", **kw)
    return s


def request(images=()):
    from pptt.llm.base import TaskRequest
    return TaskRequest(task=TASKS["label_purpose"], payload=SMOKE_TEST_PAYLOAD, origin=Origin.REFERENCE, images=images)


def test_anthropic_structured_output_with_fallbacks():
    client = FakeAnthropicClient([(json.dumps(GOOD), "end_turn")])
    r = AnthropicProvider(anth(), client=client).run(request())
    assert r.status == "ok" and r.data == GOOD
    kind, params = client.calls[0]
    assert kind == "beta" and params["betas"] == [FALLBACK_BETA] and params["fallbacks"] == "default"
    assert params["output_config"]["format"]["type"] == "json_schema"
    assert params["output_config"]["effort"] == "medium"
    assert "thinking" not in params and "temperature" not in params


def test_anthropic_without_fallbacks():
    client = FakeAnthropicClient([(json.dumps(GOOD), "end_turn")])
    AnthropicProvider(anth(fallbacks="none"), client=client).run(request())
    assert client.calls[0][0] == "std"


def test_anthropic_retries_without_fallbacks_when_unsupported():
    import anthropic
    import httpx
    err = anthropic.BadRequestError("fallbacks is not supported for this model",
                                    response=httpx.Response(400, request=httpx.Request("POST", "https://x")), body=None)
    client = FakeAnthropicClient([(json.dumps(GOOD), "end_turn")], beta_error=err)
    r = AnthropicProvider(anth(), client=client).run(request())
    assert r.status == "ok" and [k for k, _ in client.calls] == ["beta", "std"]


def test_anthropic_refusal_is_unavailable():
    client = FakeAnthropicClient([("", "refusal")])
    r = AnthropicProvider(anth(), client=client).run(request())
    assert r.status == "unavailable" and "declined" in r.detail


def test_anthropic_images_become_image_blocks():
    client = FakeAnthropicClient([(json.dumps(GOOD), "end_turn")])
    AnthropicProvider(anth(), client=client).run(request(images=(Image("image/png", b"abc", "render"),)))
    blocks = client.calls[0][1]["messages"][0]["content"]
    assert blocks[1]["type"] == "image" and blocks[1]["source"]["type"] == "base64"


def test_anthropic_missing_key_env(monkeypatch):
    monkeypatch.delenv("NO_SUCH_KEY", raising=False)
    r = AnthropicProvider(anth(api_key_env="NO_SUCH_KEY")).run(request())
    assert r.status == "unavailable" and "NO_SUCH_KEY" in r.detail


def test_every_task_schema_is_strict():
    """Answer schemas must suit structured-output features: closed objects, every property required."""
    def walk(s):
        if s.get("type") == "object":
            assert s.get("additionalProperties") is False
            assert set(s.get("required", [])) == set(s.get("properties", {}))
            for v in s["properties"].values():
                walk(v)
        if s.get("type") == "array":
            walk(s["items"])
    for task in TASKS.values():
        walk(task.output_schema)
