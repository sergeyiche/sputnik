"""RAG pipeline: retrieve context from knowledge base and generate answer."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from packages.knowledge.base import RetrievedChunk, VectorStore
from packages.knowledge.policy import sanitize_context_text
from packages.knowledge.sources import SourceCatalog
from packages.rag.citations import normalize_citations, strip_citations
from packages.rag.prompts import (
    build_rag_user_message,
    get_system_prompt,
    strip_trailing_disclaimer,
)
from packages.rag.trace import TurnTrace
from packages.security.answer_guard import append_nutrition_link, guard_answer, is_medication_question
from packages.security.disclaimer import (
    CRISIS_ANSWER,
    EMPTY_INPUT_ANSWER,
    MEDICAL_DISCLAIMER,
    PROVIDER_REFUSAL_ANSWER,
    is_crisis_query,
    is_provider_refusal,
    is_suspicious_query,
)

EMPTY_CONTEXT = "Релевантных фрагментов базы знаний по этому вопросу нет."
HISTORY_MESSAGES = 8
ANSWER_DEPTH_SUFFIX = """

Формат ответа для этого вопроса:
- Дай 2–3 содержательных абзаца связного текста; не заменяй их списком или набором заголовков.
- В конце задай один уместный вопрос, который продолжает тему и помогает выбрать следующий шаг. Не используй шаблонное «чем ещё помочь?».
- Не задавай вопрос только в острой ситуации или если человек прямо просит без вопросов.
"""


def _token_usage(response: object) -> tuple[int, int]:
    meta = getattr(response, "usage_metadata", None) or {}
    if isinstance(meta, dict) and (meta.get("input_tokens") or meta.get("output_tokens")):
        return int(meta.get("input_tokens") or 0), int(meta.get("output_tokens") or 0)
    raw = getattr(response, "response_metadata", None) or {}
    usage = {}
    if isinstance(raw, dict):
        usage = raw.get("token_usage") or raw.get("usage") or {}
    if not isinstance(usage, dict):
        return 0, 0
    return int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)

SUSPICIOUS_ANSWER = (
    "Я могу помочь только с вопросами по материалам этой организации. "
    "Пожалуйста, переформулируйте ваш вопрос."
)

_CITATION_MARKER = re.compile(r"\[(\d+(?:\s*[,;]\s*\d+)*)\]")


def _message_payload(messages: list[BaseMessage]) -> list[dict]:
    payload: list[dict] = []
    for message in messages:
        role = "assistant"
        if isinstance(message, SystemMessage):
            role = "system"
        elif isinstance(message, HumanMessage):
            role = "user"
        payload.append({"role": role, "content": message.content})
    return payload


def _raw_citations(text: str) -> list[int]:
    numbers: list[int] = []
    for match in _CITATION_MARKER.finditer(text or ""):
        for raw in re.split(r"\s*[,;]\s*", match.group(1)):
            try:
                value = int(raw)
            except ValueError:
                continue
            if value not in numbers:
                numbers.append(value)
    return numbers


def _usage_from_chunk(chunk: object) -> tuple[int, int] | None:
    meta = getattr(chunk, "usage_metadata", None) or {}
    if isinstance(meta, dict) and (meta.get("input_tokens") or meta.get("output_tokens")):
        return int(meta.get("input_tokens") or 0), int(meta.get("output_tokens") or 0)
    raw = getattr(chunk, "response_metadata", None) or {}
    usage = {}
    if isinstance(raw, dict):
        usage = raw.get("token_usage") or raw.get("usage") or {}
    if isinstance(usage, dict) and (
        usage.get("prompt_tokens") or usage.get("completion_tokens")
    ):
        return int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
    return None


def _chunk_payload(chunk: RetrievedChunk, *, in_context: bool) -> dict:
    metadata = chunk.metadata or {}
    return {
        "source": chunk.source,
        "chunk_index": metadata.get("chunk_index"),
        "score": chunk.score,
        "content": chunk.content,
        "in_context": in_context,
        "cited": False,
        "hidden": False,
    }


@dataclass
class RAGResponse:
    answer: str
    sources: list[dict]
    chunks_used: int
    tokens_in: int = 0
    tokens_out: int = 0
    skills: list[dict] | None = None
    trace: TurnTrace | None = None


def _has_answer_depth(skills: list[dict] | None) -> bool:
    return any(str(item.get("name") or "") == "answer-depth" for item in (skills or []))


_SHORT_REPLIES = {
    "спасибо",
    "благодарю",
    "привет",
    "здравствуйте",
    "здравствуй",
    "добрый день",
    "добрый вечер",
    "доброе утро",
    "пока",
    "до свидания",
    "да",
    "нет",
    "хорошо",
    "понятно",
    "ок",
}


def _should_apply_depth(question: str, skills: list[dict] | None) -> bool:
    if not _has_answer_depth(skills):
        return False
    text = " ".join(question.strip().split())
    if len(re.findall(r"[A-Za-zА-Яа-яЁё]+", text)) < 3:
        return False
    normalized = text.casefold().strip(" .,!?;:")
    if normalized in _SHORT_REPLIES:
        return False
    if re.match(r"^(?:привет|здравствуй|добрый|спасибо|благодарю|пока|до свидания)\b", normalized):
        return False
    return True


class RAGPipeline:
    def __init__(
        self,
        llm: BaseChatModel,
        vector_store: VectorStore,
        top_k: int = 5,
        source_catalog: SourceCatalog | None = None,
        prompt_text: Callable[[], str] | None = None,
        disclaimer: str | None = None,
        show_sources: bool = True,
    ) -> None:
        self._llm = llm
        self._vector_store = vector_store
        self._top_k = top_k
        self._source_catalog = source_catalog
        self._prompt_text = prompt_text or get_system_prompt
        self._disclaimer = disclaimer or MEDICAL_DISCLAIMER
        self._show_sources = show_sources

    @property
    def llm(self) -> BaseChatModel:
        return self._llm

    def model_info(self) -> dict:
        provider = os.getenv("LLM_PROVIDER", "gigachat").lower()
        if provider == "openai":
            name = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        else:
            name = os.getenv("GIGACHAT_MODEL", "GigaChat-2")
        return {
            "provider": provider,
            "name": name,
            "temperature": float(os.getenv("LLM_TEMPERATURE", "0.3")),
            "max_tokens": int(os.getenv("LLM_MAX_TOKENS", "1200")),
            "timeout_seconds": float(os.getenv("GIGACHAT_TIMEOUT", "60")),
        }

    def _describe_source(self, document: str) -> dict:
        if self._source_catalog is None:
            return {"source": document, "title": document.rsplit(".", 1)[0], "url": None}
        return self._source_catalog.describe(document)

    def _is_hidden(self, document: str) -> bool:
        return self._source_catalog is not None and self._source_catalog.resolve(document).hidden

    @staticmethod
    def _document_numbers(chunks: list[RetrievedChunk]) -> dict[str, int]:
        """Number documents (not chunks) in order of first appearance."""
        numbers: dict[str, int] = {}
        for chunk in chunks:
            numbers.setdefault(chunk.source, len(numbers) + 1)
        return numbers

    def _format_context(self, chunks: list[RetrievedChunk]) -> str:
        numbers = self._document_numbers(chunks)
        by_document: dict[str, list[str]] = {}
        for chunk in chunks:
            by_document.setdefault(chunk.source, []).append(chunk.content.strip())

        parts: list[str] = []
        for document, number in numbers.items():
            title = self._describe_source(document)["title"]
            fragments = [
                sanitize_context_text(chunk.strip())
                for chunk in by_document[document]
            ]
            fragments = [fragment for fragment in fragments if fragment]
            if not fragments:
                continue
            body = "\n…\n".join(fragments)
            parts.append(f"[{number}] Документ: «{title}»\n{body}")
        return "\n\n".join(parts)

    def _finalize_answer(
        self,
        answer: str,
        chunks: list[RetrievedChunk],
        *,
        trace: TurnTrace | None = None,
    ) -> tuple[str, list[dict]]:
        """Normalize citations and return only the sources actually cited in the answer."""
        numbers = self._document_numbers(chunks)
        visible = {doc: n for doc, n in numbers.items() if not self._is_hidden(doc)}
        raw = _raw_citations(answer)
        hidden_numbers = [n for doc, n in numbers.items() if self._is_hidden(doc)]

        if not self._show_sources:
            cleaned, cited = strip_citations(answer), []
        else:
            cleaned, cited = normalize_citations(answer, set(visible.values()))

        best_score: dict[str, float | None] = {}
        for chunk in chunks:
            current = best_score.get(chunk.source)
            if current is None or (chunk.score is not None and chunk.score < current):
                best_score[chunk.source] = chunk.score

        by_number = {n: doc for doc, n in visible.items()}
        sources = [
            {"index": number, **self._describe_source(by_number[number]), "score": best_score.get(by_number[number])}
            for number in sorted(cited)
        ]
        citations = {
            "raw": raw,
            "valid": list(cited),
            "removed": [number for number in raw if number not in cited],
            "hidden": hidden_numbers,
        }
        if trace is not None:
            cited_set = set(cited)
            for item in (trace.retrieval.get("chunks") or []):
                number = numbers.get(str(item.get("source") or ""))
                if number is not None and number in cited_set:
                    item["cited"] = True
                item["hidden"] = bool(number is not None and number in hidden_numbers)
            trace.result["citations"] = citations
            trace.result["sources"] = sources
        return cleaned, sources

    def _retrieve(
        self,
        query: str,
        *,
        boost_sources: list[str] | None = None,
        boost_limit: int = 1,
        extra_chunks: list[RetrievedChunk] | None = None,
        trace: TurnTrace | None = None,
    ) -> list[RetrievedChunk]:
        fetch_k = max(self._top_k, int(os.getenv("RAG_FETCH_K", str(self._top_k * 2))))
        max_distance = os.getenv("RAG_MAX_DISTANCE", "").strip()
        chunks = self._vector_store.similarity_search(query, k=fetch_k)
        found = len(chunks)

        if max_distance:
            try:
                limit = float(max_distance)
                # Chroma/LangChain scores here are distances — lower is better
                chunks = [c for c in chunks if c.score is not None and c.score <= limit]
            except ValueError:
                pass
        after_distance = len(chunks)

        # Prefer source diversity among top results
        selected: list[RetrievedChunk] = []
        per_source: dict[str, int] = {}
        for chunk in chunks:
            count = per_source.get(chunk.source, 0)
            if count >= 2 and len(selected) >= self._top_k // 2:
                continue
            selected.append(chunk)
            per_source[chunk.source] = count + 1
            if len(selected) >= self._top_k:
                break
        after_diversity = len(selected)

        if len(selected) < min(self._top_k, len(chunks)):
            for chunk in chunks:
                if chunk in selected:
                    continue
                selected.append(chunk)
                if len(selected) >= self._top_k:
                    break

        if boost_sources:
            boosted = self._vector_store.chunks_for_sources(
                boost_sources,
                limit_per=max(1, boost_limit),
            )
            # Prepend boosted chunks so they get citation numbers when used.
            # Do not deduplicate by source: a source can contribute several
            # sections (e.g. "как вступить" lives in a later chunk of a long
            # project guide).
            present_content = {chunk.content for chunk in selected}
            for chunk in reversed(boosted):
                if chunk.content in present_content:
                    continue
                selected.insert(0, chunk)
                present_content.add(chunk.content)

        if extra_chunks:
            exact_sources = {chunk.source for chunk in extra_chunks}
            # Exact lookup rows supersede semantic chunks from the same document,
            # otherwise top-k may mix doctors from other cities into the context.
            selected = [chunk for chunk in selected if chunk.source not in exact_sources]
            selected = [*extra_chunks, *selected]

        if trace is not None:
            trace.retrieval = {
                "query": query,
                "top_k": self._top_k,
                "fetch_k": fetch_k,
                "max_distance": max_distance or None,
                "boost_sources": list(boost_sources or []),
                "exact_lookup": bool(extra_chunks),
                "found": found,
                "chunks": [_chunk_payload(chunk, in_context=True) for chunk in selected],
                "dropped": {
                    "by_distance": max(0, found - after_distance),
                    "by_diversity": max(0, after_distance - after_diversity),
                    "duplicates": 0,
                },
            }

        return selected
    def _history_messages(self, history: list[dict[str, str]] | None) -> list[BaseMessage]:
        messages: list[BaseMessage] = []
        if not history:
            return messages
        for msg in history[-HISTORY_MESSAGES:]:
            content = (msg.get("content") or "").strip()
            if not content:
                continue
            if msg["role"] == "user":
                messages.append(HumanMessage(content=content))
            elif msg["role"] == "assistant":
                messages.append(AIMessage(content=strip_citations(strip_trailing_disclaimer(content))))
        return messages

    def _build_messages(
        self,
        question: str,
        chunks: list[RetrievedChunk],
        history: list[dict[str, str]] | None,
        *,
        topic: str = "",
        meaning: str = "",
        system_prompt: str | None = None,
        exact_lookup: bool = False,
        style_suffix: str = "",
        trace: TurnTrace | None = None,
    ) -> list[BaseMessage]:
        context = self._format_context(chunks) if chunks else EMPTY_CONTEXT
        system_text = system_prompt if system_prompt is not None else self._prompt_text()
        if exact_lookup:
            system_text = (
                system_text.rstrip()
                + "\n\n## Точная выборка\n"
                + "В контексте — полный список специалистов по выбранному фильтру. "
                + "Перечисли всех специалистов из этого списка, включая неврологов "
                + "и врачей других специализаций; не сокращай его до одних «паркинсонологов».\n"
            )
        user_text = build_rag_user_message(
            question,
            context,
            cite_sources=self._show_sources,
            topic=topic,
            meaning=meaning,
            exact_lookup=exact_lookup,
        )
        if style_suffix:
            user_text = f"{user_text.rstrip()}\n{style_suffix.strip()}\n"
        history_messages = self._history_messages(history)
        messages = [
            SystemMessage(content=system_text),
            *history_messages,
            HumanMessage(content=user_text),
        ]
        if trace is not None:
            trace.prompt.update(
                {
                    "system": system_text,
                    "messages": _message_payload(messages),
                    "history_messages": len(history_messages),
                    "style_suffix_applied": bool(style_suffix),
                    "exact_lookup_block": bool(exact_lookup),
                    "show_sources": self._show_sources,
                }
            )
        return messages

    def query(
        self,
        question: str,
        history: list[dict[str, str]] | None = None,
        *,
        search_query: str | None = None,
        topic: str = "",
        meaning: str = "",
        system_prompt: str | None = None,
        boost_sources: list[str] | None = None,
        boost_limit: int = 1,
        extra_chunks: list[RetrievedChunk] | None = None,
        skills: list[dict] | None = None,
        trace: TurnTrace | None = None,
    ) -> RAGResponse:
        started = time.perf_counter()
        if trace is not None:
            trace.model = self.model_info()
        if not (question or "").strip():
            if trace is not None:
                trace.set_result(
                    status="direct",
                    answer=EMPTY_INPUT_ANSWER,
                    llm_called=False,
                    reason="empty_input",
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )
            return RAGResponse(
                answer=EMPTY_INPUT_ANSWER,
                sources=[],
                chunks_used=0,
                skills=skills or [],
                trace=trace,
            )
        if is_suspicious_query(question):
            if trace is not None:
                trace.set_result(
                    status="direct",
                    answer=SUSPICIOUS_ANSWER,
                    llm_called=False,
                    reason="suspicious",
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )
            return RAGResponse(
                answer=SUSPICIOUS_ANSWER,
                sources=[],
                chunks_used=0,
                skills=skills or [],
                trace=trace,
            )
        if is_crisis_query(question):
            if trace is not None:
                trace.set_result(
                    status="direct",
                    answer=CRISIS_ANSWER,
                    llm_called=False,
                    reason="crisis",
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )
            return RAGResponse(
                answer=CRISIS_ANSWER,
                sources=[],
                chunks_used=0,
                skills=skills or [],
                trace=trace,
            )

        chunks = self._retrieve(
            (search_query or question).strip(),
            boost_sources=boost_sources,
            boost_limit=boost_limit,
            extra_chunks=extra_chunks,
            trace=trace,
        )

        depth_suffix = ANSWER_DEPTH_SUFFIX if _should_apply_depth(question, skills) else ""
        messages = self._build_messages(
            question,
            chunks,
            history,
            topic=topic,
            meaning=meaning,
            system_prompt=system_prompt,
            exact_lookup=bool(extra_chunks),
            style_suffix=depth_suffix,
            trace=trace,
        )
        llm_started = time.perf_counter()
        response = self._llm.invoke(messages)
        latency_ms = int((time.perf_counter() - llm_started) * 1000)
        raw_answer = response.content if isinstance(response.content, str) else str(response.content)
        tokens_in, tokens_out = _token_usage(response)
        if is_provider_refusal(raw_answer):
            answer_text, sources = PROVIDER_REFUSAL_ANSWER, []
            if trace is not None:
                trace.set_result(
                    status="provider_refusal",
                    answer=answer_text,
                    raw_answer=raw_answer,
                    llm_called=True,
                    reason="provider_refusal",
                    sources=sources,
                    citations={"raw": [], "valid": [], "removed": [], "hidden": []},
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    latency_ms=latency_ms,
                )
            return RAGResponse(
                answer=answer_text,
                sources=sources,
                chunks_used=len(chunks),
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                skills=skills or [],
                trace=trace,
            )
        answer_text, sources = self._finalize_answer(raw_answer, chunks, trace=trace)
        guarded_answer, guard = guard_answer(question, answer_text)
        guard_reason = None
        if guard:
            answer_text = guarded_answer
            sources = []
            guard_reason = f"guard_{guard}"
            if trace is not None:
                trace.result["citations"] = {
                    "raw": [],
                    "valid": [],
                    "removed": [],
                    "hidden": [],
                }
        else:
            answer_text, nutrition_added = append_nutrition_link(answer_text, question, skills)
            if nutrition_added:
                guard_reason = "nutrition_link_appended"

        if trace is not None:
            trace.set_result(
                status="ok",
                answer=answer_text,
                raw_answer=raw_answer,
                llm_called=True,
                reason=guard_reason,
                sources=sources,
                citations=trace.result.get("citations"),
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                latency_ms=latency_ms,
            )

        return RAGResponse(
            answer=answer_text,
            sources=sources,
            chunks_used=len(chunks),
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            skills=skills or [],
            trace=trace,
        )

    async def astream_query(
        self,
        question: str,
        history: list[dict[str, str]] | None = None,
        *,
        search_query: str | None = None,
        topic: str = "",
        meaning: str = "",
        system_prompt: str | None = None,
        boost_sources: list[str] | None = None,
        boost_limit: int = 1,
        extra_chunks: list[RetrievedChunk] | None = None,
        skills: list[dict] | None = None,
        suffix: str = "",
        trace: TurnTrace | None = None,
    ):
        """Async generator for SSE: yields text tokens, then a final ``{"sources": [...]}`` dict.

        Tokens are sent as generated, so citation markers are not normalized in the stream.
        """
        started = time.perf_counter()
        if trace is not None:
            trace.model = self.model_info()
        if not (question or "").strip():
            if trace is not None:
                trace.set_result(
                    status="direct",
                    answer=EMPTY_INPUT_ANSWER,
                    llm_called=False,
                    reason="empty_input",
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )
            yield EMPTY_INPUT_ANSWER
            return
        if is_suspicious_query(question):
            if trace is not None:
                trace.set_result(
                    status="direct",
                    answer=SUSPICIOUS_ANSWER,
                    llm_called=False,
                    reason="suspicious",
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )
            yield SUSPICIOUS_ANSWER
            return
        if is_crisis_query(question):
            if trace is not None:
                trace.set_result(
                    status="direct",
                    answer=CRISIS_ANSWER,
                    llm_called=False,
                    reason="crisis",
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )
            yield CRISIS_ANSWER
            return

        chunks = self._retrieve(
            (search_query or question).strip(),
            boost_sources=boost_sources,
            boost_limit=boost_limit,
            extra_chunks=extra_chunks,
            trace=trace,
        )

        depth_suffix = ANSWER_DEPTH_SUFFIX if _should_apply_depth(question, skills) else ""
        messages = self._build_messages(
            question,
            chunks,
            history,
            topic=topic,
            meaning=meaning,
            system_prompt=system_prompt,
            exact_lookup=bool(extra_chunks),
            style_suffix=depth_suffix,
            trace=trace,
        )

        # Medication answers are buffered: a dose/titration phrase can appear
        # anywhere, so it must be guarded before the first token is shown.
        if is_medication_question(question):
            full_text = ""
            usage = None
            first_token_ms = None
            async for token in self._llm.astream(messages):
                current_usage = _usage_from_chunk(token)
                if current_usage is not None:
                    usage = current_usage
                if token.content:
                    if first_token_ms is None:
                        first_token_ms = int((time.perf_counter() - started) * 1000)
                    text = token.content if isinstance(token.content, str) else str(token.content)
                    full_text += text
            if is_provider_refusal(full_text):
                answer_text, sources = PROVIDER_REFUSAL_ANSWER, []
                status = "provider_refusal"
                reason = "provider_refusal"
            else:
                answer_text, sources = self._finalize_answer(full_text, chunks, trace=trace)
                answered, guard = guard_answer(question, answer_text)
                if guard:
                    answer_text, sources = answered, []
                    reason = f"guard_{guard}"
                    if trace is not None:
                        trace.result["citations"] = {
                            "raw": [],
                            "valid": [],
                            "removed": [],
                            "hidden": [],
                        }
                else:
                    answer_text, nutrition_added = append_nutrition_link(
                        answer_text, question, skills
                    )
                    reason = "nutrition_link_appended" if nutrition_added else None
                status = "ok"
            if suffix and status != "provider_refusal":
                answer_text = f"{answer_text.rstrip()}\n\n{suffix.strip()}"
            if trace is not None:
                trace.set_result(
                    status=status,
                    answer=answer_text,
                    raw_answer=full_text,
                    llm_called=True,
                    reason=reason,
                    sources=sources,
                    citations=trace.result.get("citations"),
                    tokens_in=usage[0] if usage else None,
                    tokens_out=usage[1] if usage else None,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    first_token_ms=first_token_ms,
                )
            yield answer_text
            yield {"sources": sources, "skills": skills or []}
            return

        full_text = ""
        first_token_ms: int | None = None
        usage: tuple[int, int] | None = None
        probe = ""
        streaming_started = False
        refusal = False
        async for token in self._llm.astream(messages):
            current_usage = _usage_from_chunk(token)
            if current_usage is not None:
                usage = current_usage
            if token.content:
                if first_token_ms is None:
                    first_token_ms = int((time.perf_counter() - started) * 1000)
                text = token.content if isinstance(token.content, str) else str(token.content)
                full_text += text
                if not streaming_started:
                    probe += text
                    if is_provider_refusal(probe):
                        refusal = True
                        break
                    if len(probe) >= 160:
                        streaming_started = True
                        yield probe
                        probe = ""
                else:
                    yield text
        if refusal:
            raw_refusal = full_text
            full_text = PROVIDER_REFUSAL_ANSWER
            if trace is not None:
                trace.set_result(
                    status="provider_refusal",
                    answer=full_text,
                    raw_answer=raw_refusal,
                    llm_called=True,
                    reason="provider_refusal",
                    sources=[],
                    citations={"raw": [], "valid": [], "removed": [], "hidden": []},
                    tokens_in=usage[0] if usage else None,
                    tokens_out=usage[1] if usage else None,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    first_token_ms=first_token_ms,
                )
            yield full_text
            yield {"sources": [], "skills": skills or []}
            return
        if probe and not streaming_started:
            yield probe

        suffix = (suffix or "").strip()
        if suffix:
            addition = f"\n\n{suffix}"
            full_text += addition
            yield addition
        _, sources = self._finalize_answer(full_text, chunks, trace=trace)
        before_link = full_text
        full_text, nutrition_added = append_nutrition_link(full_text, question, skills)
        if nutrition_added:
            yield full_text[len(before_link):]
        if trace is not None:
            trace.set_result(
                status="ok",
                answer=full_text,
                raw_answer=full_text,
                llm_called=True,
                reason="nutrition_link_appended" if nutrition_added else None,
                sources=sources,
                citations=trace.result.get("citations"),
                tokens_in=usage[0] if usage else None,
                tokens_out=usage[1] if usage else None,
                latency_ms=int((time.perf_counter() - started) * 1000),
                first_token_ms=first_token_ms,
            )
        yield {"sources": sources, "skills": skills or []}
