"""Resolve an admin deep link or explicit ids into a quality target."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, urlsplit

from packages.quality.errors import QualityError


@dataclass(frozen=True)
class QualityTarget:
    session_id: str
    message_id: int | None


def _invalid(message: str, *, hint: str = "") -> QualityError:
    return QualityError(
        "INVALID_LINK",
        message,
        status_code=422,
        hint=hint or "Скопируйте ссылку из админки или передайте session_id и message_id",
    )


def _message_id(value: str | None) -> int | None:
    if value is None or not str(value).strip():
        return None
    try:
        parsed = int(str(value).strip())
    except ValueError as exc:
        raise _invalid("message_id в ссылке должен быть целым числом") from exc
    if parsed <= 0:
        raise _invalid("message_id должен быть положительным")
    return parsed


def _clean_session(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > 128 or any(char in cleaned for char in "/\\\x00\r\n\t"):
        raise _invalid("Некорректный session_id")
    return cleaned


def parse_quality_link(
    *,
    url: str | None = None,
    session_id: str | None = None,
    message_id: int | None = None,
) -> QualityTarget:
    """Accept ``/admin/sessions?session=…&trace=…`` or explicit ids.

    The URL host is intentionally ignored: the tenant is taken from the agent
    grant.  A session-only link is valid; its message is resolved separately
    from the session transcript.
    """

    resolved_session = _clean_session(session_id)
    resolved_message = message_id
    if resolved_message is not None and resolved_message <= 0:
        raise _invalid("message_id должен быть положительным")

    if url:
        parts = urlsplit(url.strip())
        segments = [unquote(part) for part in parts.path.split("/") if part]
        if "sessions" not in segments:
            raise _invalid("Ссылка должна вести на сессию")
        session_index = segments.index("sessions")
        path_session = segments[session_index + 1] if session_index + 1 < len(segments) else None
        query = parse_qs(parts.query, keep_blank_values=False)
        if resolved_session is None:
            query_session = query.get("session", [None])[-1]
            resolved_session = _clean_session(query_session or path_session)
        if resolved_message is None:
            raw_message = query.get("trace", query.get("message", [None]))[-1]
            resolved_message = _message_id(raw_message)

    if resolved_session is None:
        raise _invalid("Не удалось определить session_id")
    return QualityTarget(session_id=resolved_session, message_id=resolved_message)
