"""JSON trace cache is the source of truth and is readable without SQLite."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from packages.rag import trace_cache


def _trace(tmp_path: Path, *, created_at: str = "2026-12-10T12:00:00Z", message_id: int = 42) -> dict:
    return {
        "schema_version": 1,
        "kind": "answer_trace",
        "trace_id": "trace-0001",
        "created_at": created_at,
        "tenant": {"id": 1, "slug": "acme"},
        "session": {
            "id": "sess-trace-0001",
            "message_id": message_id,
            "channel": "widget",
            "created_at": created_at,
        },
        "request": {"question": "q", "stream": False},
        "result": {"status": "ok", "llm_called": True, "answer": "a"},
    }


@pytest.fixture()
def cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "trace-cache"
    monkeypatch.setenv("ANSWER_TRACE_CACHE_DIR", str(root))
    monkeypatch.setenv("ANSWER_TRACE_ENABLED", "true")
    monkeypatch.setenv("ANSWER_TRACE_CACHE_ENABLED", "true")
    return root


def test_write_get_verify_available(cache_dir: Path) -> None:
    trace = _trace(cache_dir)
    item = trace_cache.write(trace)

    assert item.path.exists()
    assert stat.S_IMODE(item.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(item.path.parent.stat().st_mode) == 0o700
    assert trace_cache.available_ids("acme", "sess-trace-0001") == {42}
    assert trace_cache.get("acme", "sess-trace-0001", 42) == trace
    assert trace_cache.verify(42)["ok"] is True
    assert trace_cache.info(42).sha256 == item.sha256


def test_reindex_recovers_missing_index(cache_dir: Path) -> None:
    trace_cache.write(_trace(cache_dir))
    index = cache_dir / "index.jsonl"
    index.unlink()

    assert trace_cache.reindex() == 1
    assert index.exists()
    assert trace_cache.list_traces()[0]["message_id"] == 42


def test_write_conflict_does_not_overwrite(cache_dir: Path) -> None:
    trace_cache.write(_trace(cache_dir))
    changed = _trace(cache_dir)
    changed["trace_id"] = "trace-0002"
    with pytest.raises(trace_cache.TraceCacheConflict):
        trace_cache.write(changed)
    assert trace_cache.get("acme", "sess-trace-0001", 42)["trace_id"] == "trace-0001"


def test_purge_removes_old_trace_and_sidecar(cache_dir: Path) -> None:
    old = _trace(cache_dir, created_at="2020-01-01T00:00:00Z")
    item = trace_cache.write(old)
    audit = item.path.with_name("42.audit.json")
    audit.write_text(json.dumps({"kind": "answer_trace_audit"}), encoding="utf-8")

    result = trace_cache.purge(days=30)
    assert result["deleted_traces"] == 1
    assert result["deleted_sidecars"] == 1
    assert not item.path.exists()
    assert not audit.exists()
    assert trace_cache.list_traces() == []


def test_purge_dry_run_keeps_files(cache_dir: Path) -> None:
    item = trace_cache.write(_trace(cache_dir, created_at="2020-01-01T00:00:00Z"))
    result = trace_cache.purge(days=30, dry_run=True)
    assert result["deleted_traces"] == 1
    assert item.path.exists()


def test_rejects_path_traversal(cache_dir: Path) -> None:
    with pytest.raises(trace_cache.TraceCacheError):
        trace_cache.available_ids("../acme", "sess-trace-0001")
    with pytest.raises(trace_cache.TraceCacheError):
        trace_cache.path_for("acme", "../sess", 42)


def test_index_state_is_content_addressed(cache_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from packages.rag.index_state import get_index_state, record_index_state

    monkeypatch.setenv("EMBEDDINGS_PROVIDER", "local")
    monkeypatch.setenv("LOCAL_EMBEDDINGS_MODEL", "test-model")

    prepared = SimpleNamespace(
        ids=["a", "b"],
        texts=["one", "two"],
        metadatas=[{"source": "one.txt", "chunk_index": 0}, {"source": "two.txt", "chunk_index": 0}],
        document_count=2,
    )
    state = record_index_state("tenant_acme", prepared)
    loaded = get_index_state("tenant_acme")
    assert loaded is not None
    assert loaded["index_id"] == state["index_id"]
    assert loaded["chunks"] == 2

    changed = SimpleNamespace(
        ids=["a", "c"],
        texts=["one", "two changed"],
        metadatas=prepared.metadatas,
        document_count=2,
    )
    changed_state = record_index_state("tenant_acme", changed)
    assert changed_state["index_id"] != state["index_id"]
