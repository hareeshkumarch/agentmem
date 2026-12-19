from __future__ import annotations

import json

import httpx
from pydantic import BaseModel, ValidationError

from agentmem_server.config import ExtractionSettings
from agentmem_server.domain.errors import ProviderError, ProviderNotConfiguredError
from agentmem_server.extraction.base import ExtractedClaim, ExtractionRequest
from agentmem_server.extraction.prompt import EXTRACTOR_RULES, WireResult, render_request

PROMPT_VERSION = "1"


class _Message(BaseModel):
    content: str | None = None
    refusal: str | None = None


class _Choice(BaseModel):
    message: _Message
    finish_reason: str | None = None


class _Completion(BaseModel):
    choices: list[_Choice]


class OpenAICompatibleExtractor:
    def __init__(self, settings: ExtractionSettings) -> None:
        if not settings.base_url or not settings.model:
            raise ProviderNotConfiguredError(
                "the openai_compatible extraction provider needs AGENTMEM_EXTRACTION_BASE_URL and _MODEL"
            )
        headers = {"Authorization": f"Bearer {settings.api_key.get_secret_value()}"} if settings.api_key else {}
        self._client = httpx.Client(
            base_url=settings.base_url.rstrip("/"), headers=headers, timeout=settings.timeout_seconds
        )
        self._settings = settings

    @property
    def version(self) -> str:
        return f"openai_compatible:{self._settings.model}:prompt-{PROMPT_VERSION}"

    def extract(self, request: ExtractionRequest) -> list[ExtractedClaim]:
        body = {
            "model": self._settings.model,
            "max_tokens": self._settings.max_output_tokens,
            "messages": [
                {"role": "system", "content": EXTRACTOR_RULES},
                {"role": "user", "content": render_request(request)},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "memory_claims",
                    "strict": True,
                    "schema": WireResult.model_json_schema(),
                },
            },
        }
        last_error: Exception | None = None
        for _ in range(self._settings.max_retries + 1):
            try:
                response = self._client.post("/chat/completions", json=body)
                response.raise_for_status()
                completion = _Completion.model_validate(response.json())
                choice = completion.choices[0]
                if choice.message.refusal:
                    raise ProviderError(
                        f"the extraction model declined this episode: {choice.message.refusal}", retryable=False
                    )
                if choice.finish_reason == "length":
                    raise ProviderError(
                        "the extraction output was cut off; raise AGENTMEM_EXTRACTION_MAX_OUTPUT_TOKENS",
                        retryable=False,
                    )
                result = WireResult.model_validate(json.loads(choice.message.content or ""))
                return [ExtractedClaim.model_validate(claim.model_dump()) for claim in result.claims]
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500 and exc.response.status_code != 429:
                    raise ProviderError(
                        f"extraction model returned HTTP {exc.response.status_code}", retryable=False
                    ) from exc
                last_error = exc
            except httpx.TransportError as exc:
                last_error = exc
            except (ValidationError, ValueError, IndexError) as exc:
                raise ProviderError(f"extraction response was not valid: {exc}", retryable=False) from exc
        raise ProviderError(f"extraction request failed after retries: {last_error}")
