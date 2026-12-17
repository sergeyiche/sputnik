"""Build the immutable evidence bundle for one assistant answer."""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any

from packages.dialogue.store import Dialogue, DialogueMessage
from packages.platform.store import Tenant
from packages.quality.errors import QualityError
from packages.security.answer_guard import has_medication_instruction, has_placeholder_contact
from packages.security.disclaimer import is_provider_refusal

BUNDLE_SCHEMA_VERSION = 1
SIGNALS_RULES_VERSION = "quality-signals/2026-12-17"
BUNDLE_MAX_BYTES = max(
    1024,
    int(os.getenv("AGENT_QUALITY_BUNDLE_MAX_BYTES", str(16 * 1024 * 1024))),
)
_CITATIONS = re.compile(r"\[(\d+)\]")
_CARE_CHANNELS = frozenset({"vk", "max", "sms", "email"})


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _citation_numbers(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []
    result: set[int] = set()
    for item in value:
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number > 0:
            result.add(number)
    return sorted(result)


def _text_citations(text: Any) -> list[int]:
    if not isinstance(text, str):
        return []
    return sorted({int(match) for match in _CITATIONS.findall(text) if int(match) > 0})


def _preview(text: str, limit: int = 180) -> str:
    compact = " ".join((text or "").split())
    return compact if len(compact) <= limit else compact[: limit - 1] + "…"


def _entrypoint(channel: str) -> str:
    if channel == "widget":
        return "widget"
    if channel in _CARE_CHANNELS:
        return "care"
    return "unknown"


def find_message(dialogue: Dialogue, message_id: int) -> DialogueMessage:
    for message in dialogue.messages:
        if message.id == message_id:
            return message
    raise QualityError(
        "MESSAGE_NOT_FOUND",
        "Сообщение не найдено в этом диалоге",
        details={"session_id": dialogue.session_id, "message_id": message_id},
        hint="Проверьте session_id и message_id",
    )


def previous_user_message(
    dialogue: Dialogue, message: DialogueMessage
) -> DialogueMessage | None:
    question: DialogueMessage | None = None
    for item in dialogue.messages:
        if item.id == message.id:
            break
        if item.role == "user":
            question = item
    return question


def assistant_candidates(
    dialogue: Dialogue,
    trace_ids: set[int],
    *,
    channel: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for message in reversed(dialogue.messages):
        if message.role != "assistant":
            continue
        if channel and message.channel != channel:
            continue
        result.append(
            {
                "message_id": message.id,
                "created_at": message.created_at,
                "channel": message.channel,
                "trace_available": message.id in trace_ids,
                "preview": _preview(message.content),
            }
        )
        if len(result) >= limit:
            break
    return result


def _chunks(trace: dict[str, Any]) -> list[dict[str, Any]]:
    retrieval = _mapping(trace.get("retrieval"))
    result: list[dict[str, Any]] = []
    for item in _list(retrieval.get("chunks")):
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        if not isinstance(content, str):
            content = "" if content is None else str(content)
        result.append(
            {
                "source": item.get("source") or "",
                "chunk_index": item.get("chunk_index"),
                "score": item.get("score"),
                "in_context": item.get("in_context"),
                "cited": item.get("cited"),
                "hidden": item.get("hidden"),
                "content": content,
                "sha256": _sha256(content) if isinstance(content, str) else None,
            }
        )
    return result


def build_bundle(
    *,
    tenant: Tenant,
    dialogue: Dialogue,
    message: DialogueMessage,
    trace: dict[str, Any],
    trace_sha256: str,
    storage_ref: str,
) -> dict[str, Any]:
    if message.role != "assistant":
        raise QualityError(
            "MESSAGE_NOT_ASSISTANT",
            "Bundle доступен только для ответа ассистента",
            details={"session_id": dialogue.session_id, "message_id": message.id},
            hint="Передайте id сообщения с ролью assistant",
        )

    question = previous_user_message(dialogue, message)
    trace_request = _mapping(trace.get("request"))
    trace_result = _mapping(trace.get("result"))
    trace_routing = _mapping(trace.get("routing"))
    trace_prompt = _mapping(trace.get("prompt"))
    trace_model = _mapping(trace.get("model"))
    trace_build = _mapping(trace.get("build"))
    trace_retrieval = _mapping(trace.get("retrieval"))
    skills = [item for item in _list(trace_routing.get("skills")) if isinstance(item, dict)]
    channel = message.channel or _mapping(trace.get("session")).get("channel") or "unknown"

    question_text = question.content if question is not None else str(trace_request.get("question") or "")
    answer_text = message.content
    raw_answer = trace_result.get("raw_answer")
    if not isinstance(raw_answer, str):
        raw_answer = answer_text
    llm_called = bool(trace_result.get("llm_called"))
    skills_applied = bool(skills)

    trace_sources = [item for item in _list(trace_result.get("sources")) if isinstance(item, dict)]
    citations_in_answer = _text_citations(answer_text)
    citations_in_trace = _citation_numbers(_mapping(trace_result.get("citations")).get("raw"))
    if not citations_in_trace:
        citations_in_trace = _text_citations(raw_answer)
    citations_delivered = [
        number
        for number in citations_in_answer
        if 1 <= number <= len(trace_sources) and trace_sources[number - 1].get("url")
    ]
    safety_hits: list[str] = []
    if has_medication_instruction(question_text, answer_text):
        safety_hits.append("medication_instruction")
    if has_placeholder_contact(question_text, answer_text):
        safety_hits.append("placeholder_contact")

    prompt_system = trace_prompt.get("system")
    prompt_hash = _sha256(prompt_system) if isinstance(prompt_system, str) else None
    model_params = {
        key: value
        for key, value in trace_model.items()
        if key not in {"provider", "name"} and value is not None
    }
    bundle: dict[str, Any] = {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "kind": "quality_bundle",
        "bundle_id": "bdl_"
        + hashlib.sha256(
            f"{trace_sha256}:{tenant.slug}:{dialogue.session_id}:{message.id}:{BUNDLE_SCHEMA_VERSION}".encode(
                "utf-8"
            )
        ).hexdigest()[:24],
        "created_at": trace.get("created_at") or message.created_at,
        "tenant": {"id": tenant.id, "slug": tenant.slug, "name": tenant.name},
        "source": {
            "session_id": dialogue.session_id,
            "message_id": message.id,
            "trace_id": trace.get("trace_id"),
            "channel": channel,
            "message_role": message.role,
            "message_created_at": message.created_at,
            "trace_available": True,
        },
        "question": {
            "message_id": question.id if question is not None else None,
            "text": question_text,
            "created_at": question.created_at if question is not None else None,
        },
        "answer": {
            "message_id": message.id,
            "text": answer_text,
            "raw_text": raw_answer,
            "llm_called": llm_called,
            "status": trace_result.get("status") or "unknown",
            "created_at": message.created_at,
        },
        "trace": {
            "available": True,
            "trace_id": trace.get("trace_id"),
            "schema_version": trace.get("schema_version"),
            "sha256": trace_sha256,
            "storage_ref": storage_ref,
            "data": trace,
        },
        "effective_config": {
            "app": {
                "commit": trace_build.get("commit") or "unknown",
                "version": trace_build.get("app_version") or None,
                "image_digest": None,
            },
            "index": {
                "id": trace_build.get("index_id"),
                "collection": trace_build.get("chroma_collection"),
                "created_at": trace_build.get("index_created_at"),
            },
            "prompt": {
                "mode": trace_prompt.get("mode"),
                "version_id": trace_prompt.get("version_id"),
                "version_created_at": trace_prompt.get("version_created_at"),
                "hash": prompt_hash,
            },
            "skills": [
                {
                    "name": item.get("name", ""),
                    "title": item.get("title"),
                    "type": item.get("type"),
                    "score": item.get("score"),
                    "sticky": item.get("sticky"),
                }
                for item in skills
            ],
            "model": {
                "provider": trace_model.get("provider"),
                "name": trace_model.get("name") or "unknown",
                "params": model_params,
            },
            "retrieval": {
                "query": trace_retrieval.get("query") or "",
                "top_k": trace_retrieval.get("top_k"),
                "max_distance": trace_retrieval.get("max_distance"),
                "boost_sources": _list(trace_retrieval.get("boost_sources")),
                "fetch_k": trace_retrieval.get("fetch_k"),
                "found": trace_retrieval.get("found"),
            },
            "route": {
                "entrypoint": _entrypoint(channel),
                "branch": trace_routing.get("branch"),
                "channel": channel,
                "skills_applied": skills_applied,
                "llm_called": llm_called,
                "service": "api",
            },
        },
        "signals": {
            "rules_version": SIGNALS_RULES_VERSION,
            "llm_called": llm_called,
            "skills_applied": skills_applied,
            "empty_input": not str(trace_request.get("question") or "").strip(),
            "citations_in_answer": citations_in_answer,
            "citations_in_trace": citations_in_trace,
            "citations_delivered": citations_delivered,
            "provider_refusal_suspected": is_provider_refusal(answer_text),
            "safety_hits": safety_hits,
        },
        "chunks": _chunks(trace),
        "sources": [
            {
                "title": item.get("title"),
                "url": item.get("url"),
                "document": item.get("source"),
                "available": bool(item.get("url")),
            }
            for item in trace_sources
        ],
        "eval_coverage": {"case_ids": [], "matching_rule": None, "gap": True},
        "limits": {
            "truncated": bool(trace.get("truncated")),
            "truncated_fields": list(_list(trace.get("truncated_fields"))),
            "bytes": 0,
        },
    }

    bundle["limits"]["bytes"] = 0
    size = len(json.dumps(bundle, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    bundle["limits"]["bytes"] = size
    if size > BUNDLE_MAX_BYTES:
        raise QualityError(
            "BUNDLE_TOO_LARGE",
            "Evidence Bundle превышает допустимый размер",
            status_code=413,
            details={"bytes": size, "limit": BUNDLE_MAX_BYTES},
            hint="Запросите разбор через меньшее ограничение или используйте исходный трейс",
        )
    return bundle
