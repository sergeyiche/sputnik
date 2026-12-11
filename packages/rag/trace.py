"""Per-answer trace model for CMP-7.

The trace is a JSON-serialisable snapshot of what was sent to the LLM and what
came back. It is intentionally free of framework objects so it can be written
to the filesystem and read by an audit agent.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime

from packages.rag.index_state import get_index_state


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _tenant_payload(tenant) -> dict:
    if tenant is None:
        return {"id": None, "slug": "legacy"}
    return {"id": getattr(tenant, "id", None), "slug": getattr(tenant, "slug", "legacy")}


def build_info(tenant) -> dict:
    """Build metadata that is cheap to read and useful when comparing runs."""
    collection = getattr(tenant, "collection_name", None) or os.getenv(
        "CHROMA_COLLECTION", "parkinson_kb"
    )
    state = get_index_state(collection) or {}
    return {
        "commit": os.getenv("APP_COMMIT") or os.getenv("GIT_COMMIT") or "unknown",
        "app_version": os.getenv("APP_VERSION", ""),
        "chroma_collection": collection,
        "index_id": state.get("index_id"),
        "index_created_at": state.get("created_at"),
        "chunk_size": int(state.get("chunk_size") or os.getenv("RAG_CHUNK_SIZE", "800")),
        "chunk_overlap": int(state.get("chunk_overlap") or os.getenv("RAG_CHUNK_OVERLAP", "120")),
        "embedding_model": state.get("embedding_model")
        or os.getenv("LOCAL_EMBEDDINGS_MODEL", ""),
    }


@dataclass
class TurnTrace:
    schema_version: int = 1
    kind: str = "answer_trace"
    trace_id: str = ""
    created_at: str = ""
    truncated: bool = False
    truncated_fields: list[str] = field(default_factory=list)
    redaction: dict = field(default_factory=lambda: {"applied": False, "fields": []})
    build: dict = field(default_factory=dict)
    tenant: dict = field(default_factory=dict)
    session: dict = field(default_factory=dict)
    request: dict = field(default_factory=dict)
    routing: dict = field(default_factory=dict)
    retrieval: dict = field(default_factory=dict)
    prompt: dict = field(default_factory=dict)
    model: dict = field(default_factory=dict)
    result: dict = field(default_factory=dict)

    @classmethod
    def start(
        cls,
        *,
        tenant,
        session_id: str,
        question: str,
        stream: bool,
        channel: str = "widget",
    ) -> "TurnTrace":
        return cls(
            trace_id=str(uuid.uuid4()),
            created_at=now_iso(),
            build=build_info(tenant),
            tenant=_tenant_payload(tenant),
            session={
                "id": session_id,
                "channel": channel,
                "message_id": 0,
                "created_at": "",
            },
            request={"question": question, "stream": bool(stream)},
            routing={},
            retrieval={},
            prompt={},
            model={},
            result={},
        )

    def to_dict(self) -> dict:
        return asdict(self)

    def set_result(
        self,
        *,
        status: str,
        answer: str = "",
        raw_answer: str | None = None,
        llm_called: bool = False,
        reason: str | None = None,
        sources: list[dict] | None = None,
        citations: dict | None = None,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
        latency_ms: int | None = None,
        first_token_ms: int | None = None,
        error: str | None = None,
        attempts: int = 1,
        disconnected: bool = False,
    ) -> None:
        self.result = {
            "status": status,
            "llm_called": bool(llm_called),
            "answer": answer,
            "raw_answer": answer if raw_answer is None else raw_answer,
            "reason": reason,
            "sources": sources or [],
            "citations": citations or {"raw": [], "valid": [], "removed": [], "hidden": []},
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "latency_ms": latency_ms,
            "first_token_ms": first_token_ms,
            "error": error,
            "attempts": attempts,
            "disconnected": bool(disconnected),
        }
