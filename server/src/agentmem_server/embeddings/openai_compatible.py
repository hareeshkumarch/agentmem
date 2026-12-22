from __future__ import annotations

from collections.abc import Sequence

import httpx
from pydantic import BaseModel, ValidationError

from agentmem_server.domain.errors import ProviderError, ProviderNotConfiguredError
from agentmem_server.embeddings.base import l2_normalize


class _Item(BaseModel):
    index: int
    embedding: list[float]


class _Response(BaseModel):
    data: list[_Item]


class OpenAICompatibleEmbedder:
    def __init__(
        self, *, base_url: str, api_key: str | None, model: str, dimensions: int | None, timeout: float
    ) -> None:
        if not model:
            raise ProviderNotConfiguredError("AGENTMEM_EMBEDDING_MODEL is required for the openai_compatible provider")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.Client(base_url=base_url.rstrip("/"), headers=headers, timeout=timeout)
        self._model = model
        self._dimensions = dimensions

    @property
    def model_id(self) -> str:
        suffix = f":d{self._dimensions}" if self._dimensions else ""
        return f"openai_compatible:{self._model}{suffix}"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        body: dict[str, object] = {"model": self._model, "input": list(texts)}
        if self._dimensions:
            body["dimensions"] = self._dimensions
        try:
            response = self._client.post("/embeddings", json=body)
            response.raise_for_status()
            parsed = _Response.model_validate(response.json())
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            raise ProviderError(f"embedding request failed: {exc}") from exc
        ordered = sorted(parsed.data, key=lambda item: item.index)
        if [item.index for item in ordered] != list(range(len(texts))):
            raise ProviderError("embedding response does not hold exactly one vector per input", retryable=False)
        lengths = {len(item.embedding) for item in ordered}
        if len(lengths) != 1 or (self._dimensions and lengths != {self._dimensions}):
            raise ProviderError(f"embedding response has unexpected vector lengths {sorted(lengths)}", retryable=False)
        return [l2_normalize(item.embedding) for item in ordered]
