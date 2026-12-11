"""Content-addressed index manifest for CMP-7 traces.

The id changes only when the chunk set, chunking parameters or embedding model
change. It is stored next to the trace cache so a trace can be compared with a
specific index build without opening Chroma.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from packages.rag.trace_cache import _chown, root as trace_cache_root

_STATE_DIR = "index_state"


def _state_path(collection: str) -> Path:
    safe = "".join(char if char.isalnum() or char in "-_." else "_" for char in collection)
    return trace_cache_root() / _STATE_DIR / f"{safe}.json"


def _embedding_model() -> str:
    provider = os.getenv("EMBEDDINGS_PROVIDER", "local").lower()
    if provider == "gigachat":
        return os.getenv("GIGACHAT_EMBEDDINGS_MODEL", "GigaChat-2")
    return os.getenv("LOCAL_EMBEDDINGS_MODEL", "intfloat/multilingual-e5-small")


def compute_index_id(collection: str, prepared) -> str:
    manifest = {
        "collection": collection,
        "embedding_provider": os.getenv("EMBEDDINGS_PROVIDER", "local").lower(),
        "embedding_model": _embedding_model(),
        "chunk_size": int(os.getenv("RAG_CHUNK_SIZE", "800")),
        "chunk_overlap": int(os.getenv("RAG_CHUNK_OVERLAP", "120")),
        "chunks": sorted(
            [
                {
                    "source": str((metadata or {}).get("source", "")),
                    "content_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                }
                for text, metadata in zip(prepared.texts, prepared.metadatas, strict=False)
            ],
            key=lambda item: (item["source"], item["content_sha256"]),
        ),
    }
    payload = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(payload).hexdigest()


def record_index_state(collection: str, prepared) -> dict:
    state = {
        "schema_version": 1,
        "kind": "index_state",
        "collection": collection,
        "index_id": compute_index_id(collection, prepared),
        "created_at": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "documents": int(getattr(prepared, "document_count", 0)),
        "chunks": len(prepared.ids),
        "chunk_size": int(os.getenv("RAG_CHUNK_SIZE", "800")),
        "chunk_overlap": int(os.getenv("RAG_CHUNK_OVERLAP", "120")),
        "embedding_provider": os.getenv("EMBEDDINGS_PROVIDER", "local").lower(),
        "embedding_model": _embedding_model(),
    }
    path = _state_path(collection)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
        os.chmod(path, 0o600)
    except OSError:
        pass
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    _chown(path.parent)
    _chown(path)
    return state


def get_index_state(collection: str) -> dict | None:
    path = _state_path(collection)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None
