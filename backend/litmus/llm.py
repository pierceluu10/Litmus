"""Claude structured-output calls. Prompts live in prompts/<name>.txt with $placeholders (string.Template).

The LLM only ever reads numbers the grader produced; it never produces them.
"""

import json
import logging
import time
from pathlib import Path
from string import Template
from typing import TypeVar

from anthropic import APIConnectionError, APIStatusError, AsyncAnthropic
from pydantic import BaseModel, ValidationError

from litmus.config import llm_model

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
SDK_RETRIES = 3  # the SDK retries rate limits, 5xx and connection errors with exponential backoff
MAX_TOKENS = 16000
FALLBACK_BETA = "server-side-fallback-2026-07-01"  # on a safety refusal, the API re-runs the request on a fallback model
# Effort per prompt. Lookups and plain-language answers run at low effort; planning, grading follow-ups and the
# abstract keep the model default. Prompts not listed use the default.
EFFORT = {"summarize_claims": "low", "extract_conditions": "low", "chat_star": "low", "detect_conflict": "low",
          "suggest": "low", "chat_research": "low", "suggest_questions": "low",
          "autoresearch_query": "low", "autoresearch_pick": "low"}

log = logging.getLogger(__name__)

Schema = TypeVar("Schema", bound=BaseModel)
_client: AsyncAnthropic | None = None


class LLMError(RuntimeError):
    """The model failed to return a valid structured response after one repair attempt."""


def client() -> AsyncAnthropic:
    global _client
    if _client is None:
        _client = AsyncAnthropic(max_retries=SDK_RETRIES)
    return _client


def render(prompt_name: str, **values) -> str:
    text = (PROMPTS_DIR / f"{prompt_name}.txt").read_text()
    return Template(text).substitute({k: v if isinstance(v, str) else json.dumps(v, indent=1, default=str)
                                      for k, v in values.items()})


async def structured(prompt_name: str, schema: type[Schema], **values) -> Schema:
    """Render the prompt, ask for `schema`, and on a schema failure repair once with the error attached."""
    prompt = render(prompt_name, **values)
    last_error: Exception | None = None
    for attempt in range(2):
        content = prompt if attempt == 0 else (
            f"{prompt}\n\nYour previous answer was invalid: {last_error}\nReturn a corrected answer.")
        try:
            started = time.monotonic()
            effort = {"output_config": {"effort": EFFORT[prompt_name]}} if prompt_name in EFFORT else {}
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
            if response.parsed_output is None:
                raise LLMError("model returned no parsed output")
            return response.parsed_output
        except (ValidationError, LLMError, json.JSONDecodeError) as error:
            last_error = error
        except (APIStatusError, APIConnectionError) as error:
            raise LLMError(f"{prompt_name}: Anthropic API error: {error}") from error
    raise LLMError(f"{prompt_name}: invalid structured output after repair: {last_error}")


async def ok() -> bool:
    try:
        await client().models.retrieve(llm_model())
        return True
    except (APIStatusError, APIConnectionError):
        return False
