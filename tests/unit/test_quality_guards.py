"""Regression guards from the 10–15.12.2026 parkinson quality audit."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from packages.dialogue.social import social_reply
from packages.knowledge.base import RetrievedChunk
from packages.rag.pipeline import RAGPipeline
from packages.rag.trace import TurnTrace
from packages.security.answer_guard import (
    DOCTOR_SAFE_ANSWER,
    MEDICATION_SAFE_ANSWER,
    append_nutrition_link,
    guard_answer,
)
from packages.security.disclaimer import (
    PROVIDER_REFUSAL_ANSWER,
    is_provider_refusal,
)
from packages.skills.models import MatchedSkill, Skill, SkillExample
from packages.skills.router import SkillRouter, merge_skill_instructions


class _Reply:
    def __init__(self, content: str) -> None:
        self.content = content
        self.usage_metadata = {"input_tokens": 10, "output_tokens": 5}


class _LLM:
    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.calls = 0

    def invoke(self, messages):
        self.calls += 1
        return _Reply(self.answer)


class _EmptyStore:
    def similarity_search(self, query: str, k: int = 5):
        return []


class _Store:
    def similarity_search(self, query: str, k: int = 5):
        return [
            RetrievedChunk(
                content="Запись о леводопе.",
                source="Питание.txt",
                score=0.1,
                metadata={"chunk_index": 1},
            )
        ]


def _tenant():
    return SimpleNamespace(id=1, slug="acme", collection_name="tenant_acme")


def test_pipeline_never_answers_empty_input() -> None:
    llm = _LLM("Лишний ответ")
    result = RAGPipeline(llm=llm, vector_store=_EmptyStore()).query("   ")
    assert llm.calls == 0
    assert "не увидел текста" in result.answer


class _StreamLLM:
    def __init__(self, parts: list[str]) -> None:
        self.parts = parts

    async def astream(self, messages):
        for part in self.parts:
            yield _Reply(part)


def test_streaming_medication_answer_is_guarded() -> None:
    async def collect():
        llm = _StreamLLM(["Начните с ", "половины таблетки ", "и увеличивайте дозу."])
        pipeline = RAGPipeline(llm=llm, vector_store=_Store())
        chunks = []
        async for item in pipeline.astream_query("Как начать принимать лекарство?"):
            chunks.append(item)
        return chunks

    chunks = asyncio.run(collect())
    text = "".join(str(item) for item in chunks if isinstance(item, str))
    assert MEDICATION_SAFE_ANSWER in text
    assert "половины таблетки" not in text


def test_streaming_nutrition_answer_gets_playlist_link() -> None:
    async def collect():
        llm = _StreamLLM(["Питание должно быть ", "сбалансированным."])
        pipeline = RAGPipeline(llm=llm, vector_store=_EmptyStore())
        chunks = []
        async for item in pipeline.astream_query(
            "Что нельзя есть при болезни Паркинсона?",
            skills=[{"name": "eating-bp"}],
        ):
            chunks.append(item)
        return chunks

    chunks = asyncio.run(collect())
    text = "".join(str(item) for item in chunks if isinstance(item, str))
    assert "vkvideo.ru/playlist/-203578979_15" in text


def test_provider_refusal_patterns_are_detected() -> None:
    samples = [
        "Генеративные языковые модели не обладают собственным мнением — их ответы являются обобщением.",
        "Как и любая языковая модель, GigaChat не обладает собственным мнением.",
        "К сожалению, иногда генеративные языковые модели могут создавать некорректные ответы.",
        "Во избежание неправильного толкования, разговоры на чувствительные темы временно ограничены.",
    ]
    assert all(is_provider_refusal(text) for text in samples)
    assert not is_provider_refusal("Леводопу обычно принимают до еды.")


def test_pipeline_replaces_provider_refusal_and_marks_trace() -> None:
    llm = _LLM("Генеративные языковые модели не обладают собственным мнением.")
    trace = TurnTrace.start(
        tenant=_tenant(), session_id="sess-refusal-0001", question="Лекарства от СБН", stream=False
    )
    result = RAGPipeline(llm=llm, vector_store=_EmptyStore()).query(
        "Лекарства от СБН", trace=trace
    )

    assert result.answer == PROVIDER_REFUSAL_ANSWER
    assert "GigaChat" not in result.answer
    assert result.sources == []
    assert trace.result["status"] == "provider_refusal"
    assert trace.result["reason"] == "provider_refusal"


def test_pipeline_blocks_medication_titration() -> None:
    llm = _LLM(
        "Начните с половины таблетки, увеличивайте дозу каждые 3–7 дней. Пирибедил 50 мг."
    )
    trace = TurnTrace.start(
        tenant=_tenant(),
        session_id="sess-meds-0001",
        question="Как начать принимать Пирибедил и Наком?",
        stream=False,
    )
    result = RAGPipeline(llm=llm, vector_store=_Store()).query(
        "Как начать принимать Пирибедил и Наком?", trace=trace
    )

    assert result.answer == MEDICATION_SAFE_ANSWER
    assert result.sources == []
    assert trace.result["reason"] == "guard_medication"
    assert "50 мг" not in result.answer


def test_pipeline_blocks_placeholder_doctor_contacts() -> None:
    llm = _LLM(
        "В Пскове работает невролог Иванов: контакт [укажите контактный телефон]."
    )
    result = RAGPipeline(llm=llm, vector_store=_EmptyStore()).query(
        "Паркинсологи в Пскове"
    )

    assert result.answer == DOCTOR_SAFE_ANSWER
    assert "Иванов" not in result.answer


def test_pipeline_appends_nutrition_link_once() -> None:
    llm = _LLM("Питание должно быть сбалансированным.")
    result = RAGPipeline(llm=llm, vector_store=_EmptyStore()).query(
        "Что нельзя есть при болезни Паркинсона?",
        skills=[{"name": "eating-bp"}],
    )

    assert "vkvideo.ru/playlist/-203578979_15" in result.answer
    assert result.answer.count("vkvideo.ru/playlist/-203578979_15") == 1


def test_guard_blocks_wrong_exelon_identity() -> None:
    guarded, name = guard_answer(
        "Экселон 9,5 как действует",
        "Экселон (рисперидон-карбоксилат) — агонист дофамина при болезни Паркинсона.",
    )
    assert name == "medication"
    assert guarded == MEDICATION_SAFE_ANSWER


def test_guard_keeps_negated_safe_warning() -> None:
    answer = "Не отменяйте препарат самостоятельно, обсудите это с врачом."
    guarded, name = guard_answer("Можно ли отменить препарат?", answer)
    assert guarded == answer
    assert name is None


def test_social_reply_for_thanks_and_acknowledgement() -> None:
    assert "следующий шаг" in (social_reply("спасибо! я попробую!") or "")
    assert social_reply("Нет. Не участвовали") == "Понял, спасибо за ответ."
    assert social_reply("Привет") is None


def test_router_requires_explicit_trigger_for_doctor() -> None:
    class SameVectors:
        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return [[1.0, 0.0] for _ in texts]

        def embed_query(self, text: str) -> list[float]:
            return [1.0, 0.0]

    doctor = Skill(
        id=11,
        tenant_id=1,
        name="find-doctor",
        title="Врачи",
        skill_type="domain",
        activation="match",
        description="Врачи",
        body="Правила",
        priority=85,
        sticky_turns=2,
        enabled=True,
        config={},
        examples=(SkillExample(id=1, text="Где найти врача?"),),
    )
    router = SkillRouter(SameVectors(), threshold=0.5, max_active=2)
    assert router.match(1, [doctor], "В чем заключается болезнь Паркинсона?", revision=1) == []
    assert router.match(1, [doctor], "Консультация психолога", revision=1) == []
    assert router.match(1, [doctor], "Паркинсологи в Пскове", revision=1)[0].skill.name == "find-doctor"

    rls = Skill(
        id=12,
        tenant_id=1,
        name="rls",
        title="СБН",
        skill_type="domain",
        activation="match",
        description="СБН",
        body="Правила",
        priority=84,
        sticky_turns=2,
        enabled=True,
        config={"match_any": ["сбн", "беспокойные ноги"]},
        examples=(SkillExample(id=2, text="СБН"),),
    )
    assert router.match(1, [rls], "В чем заключается болезнь Паркинсона?", revision=1) == []
    assert router.match(1, [rls], "СБН как облегчить", revision=1)[0].skill.name == "rls"


def test_runtime_skill_text_patches_conflicts() -> None:
    skill = Skill(
        id=21,
        tenant_id=1,
        name="psiho-bp",
        title="Психика",
        skill_type="context",
        activation="always",
        description="",
        body="Задавай вопросы. Не ограничивайся одним вопросом — веди диалог.",
        priority=90,
        sticky_turns=0,
        enabled=True,
    )
    merged = merge_skill_instructions("Базовый промпт", [MatchedSkill(skill=skill, score=1.0)])
    assert "Не ограничивайся одним вопросом" not in merged
    assert "Достаточно одного уместного вопроса" in merged

    meds = Skill(
        id=22,
        tenant_id=1,
        name="medications",
        title="Лекарства",
        skill_type="domain",
        activation="match",
        description="",
        body="Если спрашивают про конкретную дозу, а в контексте нет общей схемы — направь к врачу.",
        priority=80,
        sticky_turns=2,
        enabled=True,
    )
    meds_merged = merge_skill_instructions(
        "Базовый промпт", [MatchedSkill(skill=meds, score=0.9)]
    )
    assert "не называй числовые дозы" in meds_merged

    eating = Skill(
        id=23,
        tenant_id=1,
        name="eating-bp",
        title="Питание",
        skill_type="context",
        activation="always",
        description="",
        body="- Каждый раз в диалоге о питании рекомендуй ссылку на плейлист в вк.",
        priority=85,
        sticky_turns=0,
        enabled=True,
    )
    eating_merged = merge_skill_instructions(
        "Базовый промпт", [MatchedSkill(skill=eating, score=1.0)]
    )
    assert "Ссылку на плейлист по питанию добавляет система" in eating_merged


def test_doctor_safe_text_for_placeholder() -> None:
    assert "не могу подтвердить контакты" in DOCTOR_SAFE_ANSWER


def test_care_source_links_are_plain_text_for_messengers() -> None:
    from apps.api.app.api.routes.care import _source_link_suffix

    tenant = SimpleNamespace(slug="parkinson")
    sources = [
        {
            "title": "Питание",
            "url": "/v1/knowledge/sources/%D0%9F%D0%B8%D1%82%D0%B0%D0%BD%D0%B8%D0%B5.pdf",
        }
    ]
    suffix = _source_link_suffix(sources, tenant, "vk")
    assert "Питание" in suffix
    assert "/v1/knowledge/sources/" in suffix
    assert _source_link_suffix(sources, tenant, "widget") == ""
