import pytest

from litmus import config


def test_provider_defaults_to_claude_and_picks_its_model(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    assert (config.llm_provider(), config.llm_model()) == ("claude", "claude-opus-5-5")
    monkeypatch.setenv("LLM_PROVIDER", "OpenAI")
    assert (config.llm_provider(), config.llm_model()) == ("openai", "gpt-5.6-luna")
    monkeypatch.setenv("LLM_MODEL", "gpt-other")
    assert config.llm_model() == "gpt-other"


def test_unknown_provider_is_rejected(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    with pytest.raises(RuntimeError, match="LLM_PROVIDER"):
        config.llm_provider()
