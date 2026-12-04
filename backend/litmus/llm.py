"""Structured-output calls to Claude or OpenAI (LLM_PROVIDER). Prompts live in prompts/<name>.txt with $placeholders
(string.Template).

The LLM only ever reads numbers the grader produced; it never produces them.
"""

import asyncio
import json
import logging
import time
from pathlib import Path
from string import Template
from typing import TypeVar

import anthropic
import openai
from pydantic import BaseModel, ValidationError

from litmus.config import llm_model, llm_provider

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
SDK_RETRIES = 3  # both SDKs retry rate limits, 5xx and connection errors with exponential backoff
MAX_TOKENS = 16000
# In-flight LLM calls, separate from GPU parallelism: 20 concurrent Claude calls hit the org's concurrent-request
# limit (429) on 2026-12-04, while 8 never have.
MAX_CONCURRENT_CALLS = 8
FALLBACK_BETA = "server-side-fallback-2026-07-01"  # Claude: on a safety refusal, the API re-runs on a fallback model
# Effort per prompt. Lookups and plain-language answers think less; planning, grading follow-ups and the abstract keep
# the model default. Prompts not listed use the default. OpenAI's "none" skips reasoning (measured on gpt-5.6-luna,
# 2026-10-17: titling 12 claims took 7.4s at the default and 4.1s at "none" with the same quality); Claude's lowest is "low".
OPENAI_EFFORT = {"summarize_claims": "none", "extract_conditions": "none", "chat_star": "low", "detect_conflict": "low",
                 "suggest": "low", "chat_research": "low", "suggest_questions": "none",
                 "autoresearch_query": "none", "autoresearch_pick": "low"}
CLAUDE_EFFORT = {name: "low" for name in OPENAI_EFFORT}

log = logging.getLogger(__name__)

Schema = TypeVar("Schema", bound=BaseModel)
API_ERRORS = (anthropic.APIStatusError, anthropic.APIConnectionError, openai.APIError)
_clients: dict[str, anthropic.AsyncAnthropic | openai.AsyncOpenAI] = {}
_calls = asyncio.Semaphore(MAX_CONCURRENT_CALLS)


class LLMError(RuntimeError):
    """The model failed to return a valid structured response after one repair attempt."""


def client():
    provider = llm_provider()
    if provider not in _clients:
        _clients[provider] = (anthropic.AsyncAnthropic(max_retries=SDK_RETRIES) if provider == "claude"
                              else openai.AsyncOpenAI(max_retries=SDK_RETRIES))
    return _clients[provider]


def render(prompt_name: str, **values) -> str:
    text = (PROMPTS_DIR / f"{prompt_name}.txt").read_text()
    return Template(text).substitute({k: v if isinstance(v, str) else json.dumps(v, indent=1, default=str)
                                      for k, v in values.items()})


async def _ask_claude(prompt_name: str, content: str, schema: type[Schema]) -> Schema:
    effort = {"output_config": {"effort": CLAUDE_EFFORT[prompt_name]}} if prompt_name in CLAUDE_EFFORT else {}
    started = time.monotonic()
    response = await client().beta.messages.parse(
        model=llm_model(), max_tokens=MAX_TOKENS, messages=[{"role": "user", "content": content}],
        output_format=schema, betas=[FALLBACK_BETA], fallbacks="default", **effort)
    usage = response.usage
    log.info("llm %s %.1fs model=%s in=%d cached=%d out=%d stop=%s", prompt_name, time.monotonic() - started,
             response.model, usage.input_tokens, usage.cache_read_input_tokens or 0, usage.output_tokens,
             response.stop_reason)
    if response.stop_reason == "refusal":
        raise LLMError(f"model refused: {response.stop_details}")
    if response.stop_reason == "max_tokens":
        raise LLMError(f"answer cut off at {MAX_TOKENS} tokens")
    return response.parsed_output


async def _ask_openai(prompt_name: str, content: str, schema: type[Schema]) -> Schema:
    effort = {"reasoning": {"effort": OPENAI_EFFORT[prompt_name]}} if prompt_name in OPENAI_EFFORT else {}
    started = time.monotonic()
    response = await client().responses.parse(model=llm_model(), input=content, text_format=schema, **effort)
    usage = response.usage
    # cached = input tokens served from OpenAI's prompt cache (automatic for a repeated prefix of 1024+ tokens)
    log.info("llm %s %.1fs in=%d cached=%d out=%d reasoning=%d", prompt_name, time.monotonic() - started,
             usage.input_tokens, usage.input_tokens_details.cached_tokens, usage.output_tokens,
             usage.output_tokens_details.reasoning_tokens)
    return response.output_parsed


async def structured(prompt_name: str, schema: type[Schema], **values) -> Schema:
    """Render the prompt, ask for `schema`, and on a schema failure repair once with the error attached."""
    prompt = render(prompt_name, **values)
    ask = _ask_claude if llm_provider() == "claude" else _ask_openai
    last_error: Exception | None = None
    for attempt in range(2):
        content = prompt if attempt == 0 else (
            f"{prompt}\n\nYour previous answer was invalid: {last_error}\nReturn a corrected answer.")
        try:
            async with _calls:
                parsed = await ask(prompt_name, content, schema)
            if parsed is None:
                raise LLMError("model returned no parsed output (refusal or empty)")
            return parsed
        except (ValidationError, LLMError, json.JSONDecodeError) as error:
            last_error = error
        except API_ERRORS as error:
            raise LLMError(f"{prompt_name}: {llm_provider()} API error: {error}") from error
    raise LLMError(f"{prompt_name}: invalid structured output after repair: {last_error}")


async def ok() -> bool:
    try:
        await client().models.retrieve(llm_model())
        return True
    except API_ERRORS:
        return False
