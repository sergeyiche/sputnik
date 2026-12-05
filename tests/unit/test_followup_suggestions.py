"""Follow-up chips must follow the dialogue and never look like an assistant prompt."""

from __future__ import annotations

from types import SimpleNamespace

from packages.dialogue.followup_suggestions import (
    choose_followup_suggestions,
    generate_followup_suggestions,
)


class _FakeLLM:
    def __init__(self, content: str | Exception) -> None:
        self.content = content
        self.calls = 0
        self.last_messages = None

    def invoke(self, messages):  # noqa: ANN001 - langchain-compatible stub
        self.calls += 1
        self.last_messages = messages
        if isinstance(self.content, Exception):
            raise self.content
        return SimpleNamespace(content=self.content)


def _generate(raw: str, **overrides) -> list[str]:
    values = {
        "question": "Что делать, если ноги застывают при ходьбе?",
        "answer": "Застывания — частая ситуация при болезни Паркинсона. " * 3,
        "history": [],
        "topic": "",
        "limit": 3,
    }
    values.update(overrides)
    return generate_followup_suggestions(_FakeLLM(raw), **values)


def test_numbered_and_bulleted_lines_are_parsed() -> None:
    raw = "1. Как ритм помогает при застываниях?\n- Какие упражнения помогают при застывании?\n• Как обсудить это с неврологом?"
    assert _generate(raw) == [
        "Как ритм помогает при застываниях?",
        "Какие упражнения помогают при застывании?",
        "Как обсудить это с неврологом?",
    ]


def test_json_array_is_supported() -> None:
    raw = '["Почему возникают застывания?", "Что помогает при застывании?", "Как подготовиться к визиту?"]'
    assert _generate(raw) == [
        "Почему возникают застывания?",
        "Что помогает при застывании?",
        "Как подготовиться к визиту?",
    ]


def test_lines_without_question_mark_and_long_lines_are_dropped() -> None:
    raw = "Это не вопрос\nКак ритм помогает при застываниях?\n" + ("Очень длинный вопрос " * 10) + "?"
    assert _generate(raw) == ["Как ритм помогает при застываниях?"]


def test_asked_question_and_history_are_not_repeated() -> None:
    raw = "Что делать, если ноги застывают при ходьбе?\nА как дела с ритмом при ходьбе?\nЧто помогает при застывании?"
    history = [{"role": "user", "content": "А как дела с ритмом при ходьбе?"}]
    assert _generate(raw, history=history) == ["Что помогает при застывании?"]


def test_assistant_like_and_commercial_questions_are_filtered() -> None:
    raw = "Хотите разберём подробнее?\nКак поддержать фонд?\nЧем я могу помочь?\nЧто помогает при застывании?"
    assert _generate(raw) == ["Что помогает при застывании?"]


def test_donation_question_is_allowed_when_the_user_asked_about_it() -> None:
    raw = "Как оформить регулярное пожертвование?"
    assert _generate(raw, question="Как поддержать фонд?") == ["Как оформить регулярное пожертвование?"]


def test_small_talk_and_failed_answers_produce_no_chips() -> None:
    assert _generate("Что дальше?", question="Спасибо") == []
    failure = "Извините, у меня не получилось обработать запрос, попробуйте позже"
    assert _generate("Что дальше?", answer=failure) == []


def test_llm_failure_is_swallowed() -> None:
    llm = _FakeLLM(RuntimeError("gigachat is down"))
    assert (
        generate_followup_suggestions(
            llm,
            question="Что делать при застываниях?",
            answer="Ответ",
        )
        == []
    )


def test_limit_is_respected() -> None:
    raw = "Как ритм помогает?\nКакие упражнения?\nКак обсудить с врачом?"
    assert _generate(raw, limit=2) == ["Как ритм помогает?", "Какие упражнения?"]


def test_bind_is_used_when_available() -> None:
    class _Bound(_FakeLLM):
        def __init__(self) -> None:
            super().__init__("Как ритм помогает?\nКакие упражнения?\nКак обсудить с врачом?")
            self.bound: dict[str, float] | None = None

        def bind(self, **kwargs):
            self.bound = kwargs
            return self

    llm = _Bound()
    generate_followup_suggestions(
        llm,
        question="Что делать при застываниях?",
        answer="Застывания обсуждают с неврологом. " * 3,
        limit=3,
    )
    assert llm.bound == {"max_tokens": 200, "temperature": 0.2}


def test_session_memory_is_added_to_the_prompt() -> None:
    llm = _FakeLLM("Как ритм помогает?\nКакие упражнения?\nКак обсудить с врачом?")
    generate_followup_suggestions(
        llm,
        question="Что делать при застываниях?",
        answer="Застывания обсуждают с неврологом. " * 3,
        memory="Город: Краснодар; Препараты: леводопа",
    )

    _, human = llm.last_messages
    assert "Краснодар" in human.content
    assert "леводопа" in human.content


def test_skill_suggestions_win_over_generation(monkeypatch) -> None:
    monkeypatch.setenv("FOLLOWUP_SUGGESTIONS_MODE", "llm")
    llm = _FakeLLM("Сгенерированный вопрос?\nЕщё один?\nТретий?")
    items = choose_followup_suggestions(
        llm,
        static=["Как справиться с тревогой?", "Что делать с апатией?"],
        question="Мне очень тревожно",
        answer="Тревога при БП — частая реакция. " * 3,
    )

    assert items == ["Как справиться с тревогой?", "Что делать с апатией?"]
    assert llm.calls == 0


def test_static_suggestions_drop_the_asked_question(monkeypatch) -> None:
    monkeypatch.setenv("FOLLOWUP_SUGGESTIONS_MODE", "llm")
    items = choose_followup_suggestions(
        _FakeLLM(""),
        static=["Мне очень тревожно", "Как справиться с тревогой?"],
        question="Мне очень тревожно",
        answer="Ответ",
    )

    assert items == ["Как справиться с тревогой?"]


def test_context_generation_when_skill_has_no_suggestions(monkeypatch) -> None:
    monkeypatch.setenv("FOLLOWUP_SUGGESTIONS_MODE", "llm")
    llm = _FakeLLM("Как снизить тревогу вечером?\nКому рассказать о страхе?\nЧто помогает при апатии?")
    items = choose_followup_suggestions(
        llm,
        static=[],
        question="Мне очень тревожно",
        answer="Тревога при БП — частая реакция. " * 3,
    )

    assert len(items) == 3
    assert llm.calls == 1


def test_static_and_off_modes_do_not_generate(monkeypatch) -> None:
    llm = _FakeLLM("Вопрос?\nВторой?\nТретий?")
    monkeypatch.setenv("FOLLOWUP_SUGGESTIONS_MODE", "static")
    assert (
        choose_followup_suggestions(
            llm,
            static=[],
            question="Мне тревожно",
            answer="Ответ",
        )
        == []
    )

    monkeypatch.setenv("FOLLOWUP_SUGGESTIONS_MODE", "off")
    assert (
        choose_followup_suggestions(
            llm,
            static=["Готовый вопрос?"],
            question="Мне тревожно",
            answer="Ответ",
        )
        == []
    )
    assert llm.calls == 0
