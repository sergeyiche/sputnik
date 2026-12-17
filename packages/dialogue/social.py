"""Small deterministic replies for social turns.

Acknowledgements and greetings should not enter retrieval: on a short "спасибо"
the vector store returns unrelated chunks and the model starts a new advice list.
"""

from __future__ import annotations

import re

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"^\s*(?:огромное\s+|большое\s+)?спасибо(?:\s+(?:вам|большое|огромное))?[\s!.,]*(?:я\s+попробую)?[\s!.,]*$", re.I),
        "Рад, что помогло. Если захотите продолжить — подскажу следующий шаг.",
    ),
    (
        re.compile(r"^\s*(?:спасибо|благодарю)(?:\s+(?:вам|большое|огромное))?[\s!.,]*$", re.I),
        "Пожалуйста! Если появятся вопросы, пишите.",
    ),
    (
        re.compile(r"^\s*(?:спасибо|благодарю)[^?]{0,80}$", re.I),
        "Рад, что помогло. Если захотите продолжить — подскажу следующий шаг.",
    ),
    (
        re.compile(r"^\s*(?:до\s+свидания|пока)[\s!.,]*$", re.I),
        "До свидания! Берегите себя.",
    ),
    (
        re.compile(r"^\s*стоп[\s!.,]*$", re.I),
        "Понял, остановка.",
    ),
    (
        re.compile(r"^\s*(?:нет|не\s+участвовал[аи]?|не\s+участвовали)(?:[\s!.,]+(?:не\s+участвовал[аи]?|не\s+участвовали))?[\s!.,]*$", re.I),
        "Понял, спасибо за ответ.",
    ),
    (
        re.compile(r"^\s*(?:да|хорошо|понятно|ясно|ок|ладно)[\s!.,]*$", re.I),
        "Хорошо.",
    ),
)


def social_reply(question: str) -> str | None:
    text = (question or "").strip()
    if not text:
        return None
    for pattern, answer in _PATTERNS:
        if pattern.match(text):
            return answer
    return None
