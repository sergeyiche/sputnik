"""Structured errors for the agent-facing API.

The contract is intentionally different from the browser admin API: an agent
needs a stable machine code, an optional hint and a retry flag instead of a
free-form ``detail`` string.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fastapi.responses import JSONResponse


@dataclass
class AgentApiError(Exception):
    status_code: int
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)
    hint: str = ""
    retryable: bool = False

    def __post_init__(self) -> None:
        super().__init__(self.message)

    def payload(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "details": self.details,
                "hint": self.hint,
                "retryable": self.retryable,
            }
        }

    def response(self) -> JSONResponse:
        return JSONResponse(status_code=self.status_code, content=self.payload())
