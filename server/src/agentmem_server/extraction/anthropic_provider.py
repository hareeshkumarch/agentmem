from __future__ import annotations

from http import HTTPStatus
from typing import Any

from pydantic import ValidationError

from agentmem_server.config import ExtractionSettings
from agentmem_server.domain.errors import ProviderError, ProviderNotConfiguredError
from agentmem_server.extraction.base import ExtractedClaim, ExtractionRequest
from agentmem_server.extraction.prompt import EXTRACTOR_RULES, WireResult, render_request

PROMPT_VERSION = "1"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicExtractor:
    def __init__(self, settings: ExtractionSettings) -> None:
        try:
            import anthropic
        except ImportError as exc:
            raise ProviderNotConfiguredError(
                "the anthropic extraction provider needs the 'anthropic' extra: "
                "pip install agentmem-store-server[anthropic]"
            ) from exc
        if not settings.model:
            raise ProviderNotConfiguredError("AGENTMEM_EXTRACTION_MODEL is required")
        options: dict[str, Any] = {"timeout": settings.timeout_seconds, "max_retries": settings.max_retries}
        if settings.api_key is not None:
            options["api_key"] = settings.api_key.get_secret_value()
        if settings.base_url:
            options["base_url"] = settings.base_url
        self._anthropic = anthropic
        self._client = anthropic.Anthropic(**options)
        self._settings = settings
        self._output_format = {"type": "json_schema", "schema": anthropic.transform_schema(WireResult)}

    @property
    def version(self) -> str:
        return f"anthropic:{self._settings.model}:prompt-{PROMPT_VERSION}"

    def extract(self, request: ExtractionRequest) -> list[ExtractedClaim]:
        kwargs: dict[str, Any] = {
            "model": self._settings.model,
            "max_tokens": self._settings.max_output_tokens,
            "system": EXTRACTOR_RULES,
            "messages": [{"role": "user", "content": render_request(request)}],
        }
        output_config: dict[str, Any] = {"format": self._output_format}
        if self._settings.effort is not None:
            output_config["effort"] = self._settings.effort
        kwargs["output_config"] = output_config
        if self._settings.server_fallbacks:
            kwargs["betas"] = [FALLBACK_BETA]
            kwargs["fallbacks"] = "default"
        try:
            response = self._client.beta.messages.create(**kwargs)
        except self._anthropic.APIConnectionError as exc:
            raise ProviderError(f"could not reach the extraction model: {exc}") from exc
        except self._anthropic.APIStatusError as exc:
            raise ProviderError(
                f"extraction model returned HTTP {exc.status_code}: {exc.message}",
                retryable=exc.status_code == HTTPStatus.TOO_MANY_REQUESTS
                or exc.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR,
            ) from exc
        if response.stop_reason == "refusal":
            category = response.stop_details.category if response.stop_details is not None else None
            raise ProviderError(f"the extraction model declined this episode (category: {category})", retryable=False)
        if response.stop_reason == "max_tokens":
            raise ProviderError(
                "the extraction output was cut off; raise AGENTMEM_EXTRACTION_MAX_OUTPUT_TOKENS", retryable=False
            )
        text = "".join(block.text for block in response.content if block.type == "text")
        if not text:
            raise ProviderError("the extraction model returned no structured output", retryable=False)
        try:
            parsed = WireResult.model_validate_json(text)
            return [ExtractedClaim.model_validate(claim.model_dump()) for claim in parsed.claims]
        except ValidationError as exc:
            raise ProviderError(f"extraction response was not valid: {exc}", retryable=False) from exc
