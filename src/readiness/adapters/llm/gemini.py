"""Gemini via the google-genai SDK. Works with Vertex AI (ADC, project + location) or an API key.

Model requests for the gemini-3 family must go to the `global` location (lesson carried over from the
V1.1 ADK code, see legacy/v1.1_adk).

Prompt caching (LLM-06): Gemini's explicit context caching needs a `cached_content` object created up front
with its own TTL and a model-dependent minimum size, and the judge's static prefix (instructions plus one
pillar's check list) is normally below that minimum, so it is not wired here; `READINESS_LLM_PROMPT_CACHING`
has no effect on this adapter. Implicit caching, where the model offers it, needs nothing from the caller and
shows up as `cached_content_token_count`, which is recorded as `cache_read_input_tokens` (and taken out of
`input_tokens`, because Gemini's prompt count includes it). Thinking tokens (`thoughts_token_count`) are billed
as output and are added to `output_tokens`; the first LLM-07 runs did not count them, so their cost figures are
a lower bound.
TODO(LLM): add explicit context caching once a prefix large enough to qualify exists (e.g. a shared control
catalogue in the system instruction)."""

from __future__ import annotations

from typing import TypeVar

from pydantic import BaseModel

from readiness.models import LLMUsage

T = TypeVar("T", bound=BaseModel)

# Vertex AI retired the Gemini 2.5 family on 2026-10-20; pick a current id and override via READINESS_LLM_MODEL.
DEFAULT_MODEL = "gemini-3.5-flash"


class GeminiLLM:
    name = "gemini"

    def __init__(
        self,
        model: str | None = None,
        project: str | None = None,
        location: str = "global",
        api_key: str | None = None,
        timeout_seconds: int = 300,
    ):
        from google import genai  # lazy: optional dependency
        from google.genai import types

        # The SDK waits for ever by default; a request the service never answers must fail, not stall the run.
        http = types.HttpOptions(timeout=timeout_seconds * 1000)  # milliseconds
        if api_key:
            self._client = genai.Client(api_key=api_key, http_options=http)
        else:
            self._client = genai.Client(vertexai=True, project=project, location=location, http_options=http)
        self.model = model or DEFAULT_MODEL
        self.last_usage: LLMUsage | None = None

    def generate_structured(self, system: str, prompt: str, schema: type[T]) -> T:
        resp = self._client.models.generate_content(
            model=self.model,
            contents=prompt,
            config={
                "system_instruction": system,
                "response_mime_type": "application/json",
                "response_schema": schema,
                "temperature": 0,
            },
        )
        meta = getattr(resp, "usage_metadata", None)
        if meta is not None:
            prompt_tok = int(getattr(meta, "prompt_token_count", 0) or 0)
            cached = int(getattr(meta, "cached_content_token_count", 0) or 0)
            # `prompt_token_count` already includes the cached part; keep the two apart so the cost estimate
            # (input + cache read) does not count it twice.
            in_tok = max(prompt_tok - cached, 0)
            # Thinking tokens are billed as output but reported separately from the answer's tokens.
            thoughts = int(getattr(meta, "thoughts_token_count", 0) or 0)
            out_tok = int(getattr(meta, "candidates_token_count", 0) or 0) + thoughts
            total = int(getattr(meta, "total_token_count", 0) or (prompt_tok + out_tok))
            self.last_usage = LLMUsage(
                provider=self.name,
                model=self.model,
                input_tokens=in_tok,
                output_tokens=out_tok,
                total_tokens=total,
                cache_read_input_tokens=cached,
            )
        parsed = getattr(resp, "parsed", None)
        if isinstance(parsed, schema):
            return parsed
        text = getattr(resp, "text", None)
        if not text:  # blocked or empty candidate: the SDK returns None rather than raising
            raise RuntimeError("Model returned no parseable structured output")
        return schema.model_validate_json(text)
