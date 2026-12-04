import asyncio
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from litmus import config, llm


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


class Answer(BaseModel):
    text: str


class FakeResponses:
    """OpenAI's responses API, recording how many parse calls overlap."""

    def __init__(self):
        self.in_flight = self.peak = 0
        self.kwargs = []

    async def parse(self, **kwargs):
        self.kwargs.append(kwargs)
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        await asyncio.sleep(0.01)
        self.in_flight -= 1
        usage = SimpleNamespace(input_tokens=10, output_tokens=5, input_tokens_details=SimpleNamespace(cached_tokens=0),
                                output_tokens_details=SimpleNamespace(reasoning_tokens=0))
        return SimpleNamespace(usage=usage, output_parsed=kwargs["text_format"](text="ok"))


async def test_openai_structured_calls_never_exceed_the_concurrency_cap(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    responses = FakeResponses()
    monkeypatch.setattr(llm, "client", lambda: SimpleNamespace(responses=responses))
    answers = await asyncio.gather(*(llm.structured("summarize_claims", Answer, items=[]) for _ in range(20)))
    print(f"peak in flight {responses.peak} of {len(answers)} calls")
    assert [a.text for a in answers] == ["ok"] * 20
    assert responses.peak == llm.MAX_CONCURRENT_CALLS
    assert responses.kwargs[0]["model"] == "gpt-5.6-luna" and responses.kwargs[0]["reasoning"] == {"effort": "none"}
