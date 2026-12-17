"""The evidence bundle is complete, stable and valid for the agent contract."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from packages.dialogue.store import DialogueStore
from packages.platform.store import PlatformStore
from packages.quality.bundle import (
    assistant_candidates,
    build_bundle,
    find_message,
)
from packages.quality.errors import QualityError
from packages.rag.trace import TurnTrace
from packages.rag.trace_cache import path_for, write as write_trace_cache

SID = "sess-bundle-0001"
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "docs" / "schemas" / "quality-bundle.schema.json"


@pytest.fixture()
def quality_env(tmp_path: Path):
    db = tmp_path / "platform.db"
    platform = PlatformStore(db)
    tenant = platform.register(
        slug="acme",
        name="Acme",
        email="info@acme.org",
        password="secret123",
    )
    tenant = platform.approve(tenant.id, prompt_path=str(tmp_path / "prompt.md"))
    dialogue = DialogueStore(db)
    sid, message_id = dialogue.record_exchange(
        SID,
        tenant_id=tenant.id,
        user_text="Что нельзя есть при БП?",
        answer_text="Ответ [1].",
        sources=[{"title": "Питание", "url": "/kb/Питание.txt"}],
        topic="Питание",
        channel="widget",
        return_ids=True,
    )
    trace = TurnTrace.start(
        tenant=tenant,
        session_id=sid,
        question="Что нельзя есть при БП?",
        stream=False,
        channel="widget",
    )
    trace.session["message_id"] = message_id
    trace.build = {
        "commit": "abc1234",
        "app_version": "2026.12.17",
        "chroma_collection": "acme_kb",
        "index_id": "idx-acme",
        "index_created_at": "2026-12-17T09:00:00Z",
    }
    trace.routing = {
        "branch": "answer",
        "search_query": "питание при БП",
        "skills": [{"name": "eating-bp", "title": "Питание", "type": "domain", "score": 1.0}],
    }
    trace.retrieval = {
        "query": "питание при БП",
        "top_k": 5,
        "chunks": [
            {
                "source": "Питание.txt",
                "chunk_index": 3,
                "score": 0.21,
                "in_context": True,
                "cited": True,
                "content": "Белковую пищу лучше перенести на ужин.",
            }
        ],
    }
    trace.prompt = {
        "mode": "version",
        "version_id": "v1",
        "version_created_at": "2026-12-17T09:00:00Z",
        "system": "Системный промпт",
    }
    trace.model = {"provider": "gigachat", "name": "GigaChat-2", "temperature": 0.3}
    trace.set_result(
        status="ok",
        answer="Ответ [1].",
        raw_answer="Ответ [1][2].",
        llm_called=True,
        sources=[
            {"title": "Питание", "url": "/kb/Питание.txt", "source": "Питание.txt"},
            {"title": "Без ссылки", "url": None, "source": "Без ссылки.txt"},
        ],
        citations={"raw": [1, 2], "valid": [1], "removed": [], "hidden": []},
    )
    trace_dict = trace.to_dict()
    write_trace_cache(trace_dict)
    path = path_for(tenant.slug, sid, message_id)
    raw = path.read_bytes()
    yield {
        "tenant": tenant,
        "dialogue": dialogue,
        "sid": sid,
        "message_id": message_id,
        "trace": trace_dict,
        "trace_sha256": hashlib.sha256(raw).hexdigest(),
        "storage_ref": f"trace_cache:{tenant.slug}/{sid}/{message_id}.json",
    }


def _build(env: dict) -> dict:
    dialogue = env["dialogue"]
    tenant = env["tenant"]
    sid = env["sid"]
    message_id = env["message_id"]
    session = dialogue.get(sid, tenant_id=tenant.id)
    assert session is not None
    message = find_message(session, message_id)
    return build_bundle(
        tenant=tenant,
        dialogue=session,
        message=message,
        trace=env["trace"],
        trace_sha256=env["trace_sha256"],
        storage_ref=env["storage_ref"],
    )


def test_bundle_is_schema_valid_and_complete(quality_env) -> None:
    bundle = _build(quality_env)
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    errors = list(Draft202012Validator(schema).iter_errors(bundle))
    assert errors == []

    assert bundle["schema_version"] == 1
    assert bundle["kind"] == "quality_bundle"
    assert bundle["tenant"]["slug"] == "acme"
    assert bundle["source"]["channel"] == "widget"
    assert bundle["question"]["text"] == "Что нельзя есть при БП?"
    assert bundle["answer"]["text"] == "Ответ [1]."
    assert bundle["answer"]["raw_text"] == "Ответ [1][2]."
    assert bundle["trace"]["sha256"] == quality_env["trace_sha256"]
    assert bundle["trace"]["data"]["kind"] == "answer_trace"
    assert bundle["effective_config"]["app"]["commit"] == "abc1234"
    assert bundle["effective_config"]["index"]["id"] == "idx-acme"
    assert bundle["effective_config"]["prompt"]["version_id"] == "v1"
    assert bundle["effective_config"]["skills"][0]["name"] == "eating-bp"
    assert bundle["effective_config"]["route"]["entrypoint"] == "widget"
    assert bundle["chunks"][0]["content"].startswith("Белковую пищу")
    assert bundle["sources"][0]["title"] == "Питание"
    assert bundle["signals"]["citations_in_answer"] == [1]
    assert bundle["signals"]["citations_in_trace"] == [1, 2]
    assert bundle["signals"]["citations_delivered"] == [1]
    assert bundle["signals"]["provider_refusal_suspected"] is False
    assert bundle["limits"]["truncated"] is False
    assert bundle["limits"]["bytes"] > 0


def test_bundle_id_and_content_are_stable(quality_env) -> None:
    first = _build(quality_env)
    second = _build(quality_env)
    assert first["bundle_id"] == second["bundle_id"]
    assert first == second
    assert first["bundle_id"].startswith("bdl_")


def test_missing_message_and_user_message_are_rejected(quality_env) -> None:
    dialogue = quality_env["dialogue"]
    tenant = quality_env["tenant"]
    session = dialogue.get(quality_env["sid"], tenant_id=tenant.id)
    assert session is not None
    with pytest.raises(QualityError) as missing:
        find_message(session, 999999)
    assert missing.value.code == "MESSAGE_NOT_FOUND"
    user_message = next(message for message in session.messages if message.role == "user")
    with pytest.raises(QualityError) as not_assistant:
        build_bundle(
            tenant=tenant,
            dialogue=session,
            message=user_message,
            trace=quality_env["trace"],
            trace_sha256=quality_env["trace_sha256"],
            storage_ref=quality_env["storage_ref"],
        )
    assert not_assistant.value.code == "MESSAGE_NOT_ASSISTANT"


def test_candidates_are_reverse_ordered_and_filter_by_channel(quality_env) -> None:
    dialogue = quality_env["dialogue"]
    tenant = quality_env["tenant"]
    session = dialogue.get(quality_env["sid"], tenant_id=tenant.id)
    assert session is not None
    candidates = assistant_candidates(
        session,
        {quality_env["message_id"]},
        channel="widget",
    )
    assert [item["message_id"] for item in candidates] == [quality_env["message_id"]]
    assert candidates[0]["trace_available"] is True
    assert assistant_candidates(session, set(), channel="vk") == []
