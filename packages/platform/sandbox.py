"""Demo sandbox: restore the ``ognivo`` tenant to its initial state.

The initial state reproduces the Oracool project — an information RAG
assistant for Parkinson's disease: its system prompt (config/parkinson_prompt_v3.md),
knowledge base (data/knowledge) and seeded skills/questions. The operator
console re-runs this reset before handing the sandbox to the next applicant.

The registry part of the reset lives in PlatformStore.reset_sandbox; this
module restores the tenant files on disk and the vector index.
"""

from __future__ import annotations

import logging
import secrets
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from packages.etl.ingest import prepare_chunks, store_chunks
from packages.knowledge.chroma_store import ChromaVectorStore, get_chroma_client, replace_collection
from packages.platform.layout import TenantLayout
from packages.rag.prompts import PROJECT_ROOT

if TYPE_CHECKING:
    from collections.abc import Callable

    from langchain_core.embeddings import Embeddings

logger = logging.getLogger(__name__)

SANDBOX_PROMPT_SOURCE = PROJECT_ROOT / "config" / "parkinson_prompt_v3.md"
SANDBOX_KNOWLEDGE_SOURCE = PROJECT_ROOT / "data" / "knowledge"
SANDBOX_SOURCES_SOURCE = PROJECT_ROOT / "data" / "knowledge_sources"
# The fund collection holds the same knowledge texts, already embedded. Cloning
# it makes the sandbox index rebuild instant and offline; a fresh ingest is the
# fallback when the fund collection is missing.
INDEX_SOURCE_COLLECTION = "parkinson_kb"

_PASSWORD_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def generate_sandbox_password() -> str:
    """Human-friendly password without ambiguous characters: xxxx-xxxx-xxxx."""
    alphabet = list(_PASSWORD_ALPHABET)
    parts = ["".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(3)]
    return "-".join(parts)


def _wipe(directory: Path) -> None:
    if not directory.exists():
        return
    for path in directory.iterdir():
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()


def reset_sandbox_files(layout: TenantLayout) -> None:
    """Restore prompt, knowledge base and sources from the Oracool project."""
    layout.ensure()
    _wipe(layout.knowledge_dir)
    _wipe(layout.sources_dir)
    _wipe(layout.prompts_dir)
    _wipe(layout.branding_dir)
    if SANDBOX_KNOWLEDGE_SOURCE.is_dir():
        for path in SANDBOX_KNOWLEDGE_SOURCE.iterdir():
            if path.is_file():
                shutil.copy2(path, layout.knowledge_dir / path.name)
    if SANDBOX_SOURCES_SOURCE.is_dir():
        for path in SANDBOX_SOURCES_SOURCE.iterdir():
            if path.is_file():
                shutil.copy2(path, layout.sources_dir / path.name)
    if SANDBOX_PROMPT_SOURCE.is_file():
        shutil.copyfile(SANDBOX_PROMPT_SOURCE, layout.prompt_file)
    else:
        logger.warning("Sandbox prompt source missing: %s", SANDBOX_PROMPT_SOURCE)


def _clone_collection(chroma_dir: str, source_name: str, target_name: str) -> bool:
    """Copy embeddings of ``source_name`` into ``target_name``. No embedding calls."""
    try:
        client = get_chroma_client(chroma_dir)
        existing = {collection.name for collection in client.list_collections()}
        if source_name not in existing:
            return False
        source = client.get_collection(source_name)
        payload = source.get(include=["embeddings", "documents", "metadatas"])
        ids = list(payload.get("ids") or [])
        if not ids:
            return False
        if target_name in existing:
            client.delete_collection(target_name)
        target = client.create_collection(target_name)
        target.upsert(
            ids=ids,
            embeddings=payload.get("embeddings") or None,
            documents=payload.get("documents") or None,
            metadatas=payload.get("metadatas") or None,
        )
    except Exception as exc:  # pragma: no cover - depends on the chroma deployment
        logger.warning("Cannot clone collection %s into %s: %s", source_name, target_name, exc)
        return False
    logger.info("Sandbox index cloned from %s to %s (%d chunks)", source_name, target_name, len(ids))
    return True


def ensure_sandbox_index(
    *,
    chroma_dir: str,
    collection_name: str,
    layout: TenantLayout,
    embeddings_factory: Callable[[], Embeddings] | None,
) -> bool:
    """Replace the sandbox collection with a fresh index of its knowledge base.

    Returns True when the index is ready (cloned, rebuilt or legitimately
    empty). Logs and returns False only when a rebuild was needed but failed.
    """
    if _clone_collection(chroma_dir, INDEX_SOURCE_COLLECTION, collection_name):
        return True
    if embeddings_factory is None:
        return False
    try:
        chunks = prepare_chunks(layout.knowledge_dir)
    except FileNotFoundError:
        return True
    except Exception:
        logger.exception("Sandbox knowledge preparation failed")
        return False
    if not chunks:
        # An empty knowledge base is a valid state: drop the stale index.
        try:
            client = get_chroma_client(chroma_dir)
            if collection_name in {item.name for item in client.list_collections()}:
                client.delete_collection(collection_name)
        except Exception as exc:  # pragma: no cover
            logger.warning("Cannot drop sandbox collection: %s", exc)
        return True
    staging = f"{collection_name}__staging_{secrets.token_hex(4)}"
    try:
        store = ChromaVectorStore(
            embeddings=embeddings_factory(),
            persist_directory=chroma_dir,
            collection_name=staging,
        )
        store_chunks(store, chunks)
        replace_collection(chroma_dir, staging, collection_name)
    except Exception:
        logger.exception("Sandbox index rebuild failed")
        return False
    return True
