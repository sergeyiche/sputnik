"""Errors raised while resolving a quality target or building a bundle."""

from __future__ import annotations

from typing import Any


class QualityError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 404,
        details: dict[str, Any] | None = None,
        hint: str = "",
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}
        self.hint = hint
