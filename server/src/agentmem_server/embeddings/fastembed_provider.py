from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from agentmem_server.domain.errors import ProviderNotConfiguredError
from agentmem_server.embeddings.base import l2_normalize


class FastEmbedEmbedder:
    def __init__(self, model: str) -> None:
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:
            raise ProviderNotConfiguredError(
                "the fastembed provider needs the 'fastembed' extra: pip install agentmem-store-server[fastembed]"
            ) from exc
        self._model_name = model
        self._model: Any = TextEmbedding(model_name=model)

    @property
    def model_id(self) -> str:
        return f"fastembed:{self._model_name}"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        return [l2_normalize([float(component) for component in vector]) for vector in self._model.embed(list(texts))]
