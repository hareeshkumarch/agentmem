from __future__ import annotations

from agentmem_server.domain.models import Model, WriteResult


class BatchItem(Model):
    index: int
    ok: bool
    result: WriteResult | None = None
    error_code: str | None = None
    error: str | None = None


class BatchResult(Model):
    items: list[BatchItem]
    applied: int
    atomic: bool
