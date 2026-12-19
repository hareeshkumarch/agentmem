from __future__ import annotations

from agentmem_server.config import ExtractionSettings
from agentmem_server.extraction.anthropic_provider import AnthropicExtractor
from agentmem_server.extraction.base import Extractor
from agentmem_server.extraction.openai_compatible import OpenAICompatibleExtractor


def build_extractor(settings: ExtractionSettings) -> Extractor | None:
    if settings.provider == "anthropic":
        return AnthropicExtractor(settings)
    if settings.provider == "openai_compatible":
        return OpenAICompatibleExtractor(settings)
    return None
