from __future__ import annotations

from typing import Protocol

from agentmem_server.domain.errors import ProviderNotConfiguredError


class TokenCounter(Protocol):
    @property
    def name(self) -> str: ...

    def count(self, text: str) -> int: ...


class Utf8ByteBound:
    @property
    def name(self) -> str:
        return "utf8-bytes"

    def count(self, text: str) -> int:
        return len(text.encode("utf-8"))


class TiktokenCounter:
    def __init__(self, encoding: str) -> None:
        try:
            import tiktoken
        except ImportError as exc:
            raise ProviderNotConfiguredError(
                "token counting with tiktoken needs the 'tiktoken' extra: pip install agentmem-store-server[tiktoken]"
            ) from exc
        self._encoding_name = encoding
        self._encoding = tiktoken.get_encoding(encoding)

    @property
    def name(self) -> str:
        return f"tiktoken:{self._encoding_name}"

    def count(self, text: str) -> int:
        return len(self._encoding.encode(text, disallowed_special=()))


def build_counter(spec: str) -> TokenCounter:
    kind, _, argument = spec.partition(":")
    if kind == "utf8-bytes":
        return Utf8ByteBound()
    if kind == "tiktoken":
        if not argument:
            raise ProviderNotConfiguredError("tiktoken token counter needs an encoding name, e.g. tiktoken:o200k_base")
        return TiktokenCounter(argument)
    raise ProviderNotConfiguredError(f"unknown token counter {spec!r}; use 'tiktoken:<encoding>' or 'utf8-bytes'")
