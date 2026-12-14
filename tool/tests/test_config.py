from __future__ import annotations

import pytest

from pptt.config import ConfigError, apply_overrides, find_secrets, load


def test_repo_config_loads(repo_root):
    cfg = load(repo_root)
    assert cfg.llm.provider == "host"
    assert cfg.require_cloud_for_reference is True
    assert cfg.strip_notes and cfg.strip_comments and cfg.strip_properties
    assert cfg.llm.reads_retained_content is True


def write(root, text):
    (root / "pptt.toml").write_text(text)


def test_secret_value_rejected(tmp_repo):
    write(tmp_repo, '[llm]\nprovider = "anthropic"\nmodel = "claude-opus-5-5"\nbase_url = "sk-ant-abcdefghijklmnop"\n')
    with pytest.raises(ConfigError, match="secrets"):
        load(tmp_repo)


def test_secret_key_rejected(tmp_repo):
    write(tmp_repo, '[llm]\napi_key = "anything"\n')
    with pytest.raises(ConfigError, match="secrets"):
        load(tmp_repo)


def test_api_key_env_is_a_name_not_a_secret(tmp_repo):
    write(tmp_repo, '[llm]\nprovider = "anthropic"\nmodel = "claude-opus-5-5"\napi_key_env = "ANTHROPIC_API_KEY"\n')
    assert load(tmp_repo).llm.api_key_env == "ANTHROPIC_API_KEY"


def test_api_key_env_must_be_a_variable_name(tmp_repo):
    write(tmp_repo, '[llm]\nprovider = "anthropic"\nmodel = "m"\napi_key_env = "not a name!"\n')
    with pytest.raises(ConfigError, match="NAME"):
        load(tmp_repo)


def test_openai_compatible_needs_base_url(tmp_repo):
    write(tmp_repo, '[llm]\nprovider = "openai_compatible"\nmodel = "x"\n')
    with pytest.raises(ConfigError, match="base_url"):
        load(tmp_repo)


def test_unknown_provider(tmp_repo):
    write(tmp_repo, '[llm]\nprovider = "magic"\n')
    with pytest.raises(ConfigError, match="provider"):
        load(tmp_repo)


def test_unknown_key(tmp_repo):
    write(tmp_repo, '[llm]\nprovidr = "host"\n')
    with pytest.raises(ConfigError, match="Unknown"):
        load(tmp_repo)


def test_per_task_override_inherits(tmp_repo):
    write(tmp_repo, '[llm]\nprovider = "host"\nvision = false\n\n[llm.tasks.review_render]\n'
                    'provider = "anthropic"\nmodel = "claude-opus-5-5"\nvision = true\n')
    cfg = load(tmp_repo)
    assert cfg.llm_for("label_purpose").provider == "host"
    rr = cfg.llm_for("review_render")
    assert rr.provider == "anthropic" and rr.vision is True and rr.max_tokens == cfg.llm.max_tokens


def test_env_override(tmp_repo, monkeypatch):
    cfg = load(tmp_repo)
    monkeypatch.setenv("PPTT_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("PPTT_LLM_MODEL", "qwen")
    monkeypatch.setenv("PPTT_LLM_BASE_URL", "http://localhost:8000/v1")
    cfg2 = apply_overrides(cfg)
    assert (cfg2.llm.provider, cfg2.llm.model, cfg2.llm.base_url) == ("openai_compatible", "qwen", "http://localhost:8000/v1")
    assert cfg2.llm_tasks == {}


def test_flag_override_beats_env(tmp_repo, monkeypatch):
    monkeypatch.setenv("PPTT_LLM_PROVIDER", "none")
    cfg = apply_overrides(load(tmp_repo), provider="host")
    assert cfg.llm.provider == "host"


def test_find_secrets_nested():
    assert find_secrets({"a": {"token": "x"}, "b": ["Bearer abcdefghijklmnopq"]}) == ["a.token", "b[0]"]
    assert find_secrets({"llm": {"api_key_env": "X", "max_tokens": 5}}) == []
