from __future__ import annotations

from agentmem_server.domain.models import Model, OperationView


class ChangePage(Model):
    changes: list[OperationView]
    cursor: str
    more: bool
