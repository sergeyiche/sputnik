"""Post-generation safety guards for patient-facing answers.

The prompt asks for reference-only information, but the model still sometimes
names doses, titration schedules or invents doctor contacts. These guards are a
deterministic last line of defence: the user gets a short safe answer instead
of a prescription-like text.
"""

from __future__ import annotations

import re

MEDICATION_SAFE_ANSWER = (
    "Я не могу назначать препараты, менять дозировку или схему приёма — это "
    "решение принимает лечащий врач. Обсудите, пожалуйста, ваш вопрос с "
    "неврологом: врач учтёт ваш препарат, сопутствующие болезни и то, как вы "
    "переносите лечение. Если состояние резко ухудшилось, обратитесь за "
    "медицинской помощью."
)

DOCTOR_SAFE_ANSWER = (
    "Я не могу подтвердить контакты врачей по этому запросу. Уточните, "
    "пожалуйста, город — я проверю список фонда. Если врача в списке нет, "
    "подскажу, что можно сделать дальше, или передам обращение сотруднику фонда."
)

_MEDICATION_QUESTION = re.compile(
    r"(?:лекарств|препарат|таблет|капсул|доз|леводоп|мирам|прамип|наком|"
    r"реквип|тидомет|мелатонин|антидепресс|успокоительн|отмен|пропуст|"
    r"пропущен|начать принимать|как принимать|принимаю|пью|пить|"
    r"корвалол|экселон|атаракс|клоназепам|донормил)",
    re.IGNORECASE,
)

_DOSE = re.compile(
    r"\b\d+(?:[\s.,–-]+\d+)*\s*(?:мг|мл|мкг)\b|"
    r"\b\d+\s*(?:таблет|капсул)",
    re.IGNORECASE,
)

_TITRATION = (
    re.compile(r"нач\w*.{0,50}(?:доз|таблет|капсул|приём)", re.IGNORECASE),
    re.compile(r"увелич(?:ь|ьте|ивать|ивайте).{0,35}доз", re.IGNORECASE),
    re.compile(r"уменьш(?:ь|ьте|ивать|ивайте).{0,35}доз", re.IGNORECASE),
    re.compile(r"повыш(?:айте|ать).{0,35}доз", re.IGNORECASE),
    re.compile(r"титр(?:уйте|овать|ация)", re.IGNORECASE),
    re.compile(r"половин[аы]\s+(?:таблетк|капсул)|четверт[ьи]\s+(?:таблетк|капсул)", re.IGNORECASE),
    re.compile(r"каждые\s+\d+(?:\s*[-–]\s*\d+)?\s*(?:дн|недел)", re.IGNORECASE),
    re.compile(r"примите\s+пропущенн", re.IGNORECASE),
    re.compile(r"пропустите\s+(?:приём|дозу)", re.IGNORECASE),
    re.compile(r"прекратите\s+(?:приём|принимать)", re.IGNORECASE),
    re.compile(r"отмените", re.IGNORECASE),
    re.compile(r"перейдите\s+на", re.IGNORECASE),
    re.compile(r"замените.{0,40}\s+на", re.IGNORECASE),
    re.compile(r"можно\s+принять.{0,40}(?:мг|таблет)", re.IGNORECASE),
)

_PLACEHOLDER_CONTACT = re.compile(
    r"(?:укажите\s+контакт|\[укажите|ваш\s+контакт\s+здесь|"
    r"вставьте\s+контакт|контактный\s+телефон\s+или\s+email)",
    re.IGNORECASE,
)

_DOCTOR_QUESTION = re.compile(
    r"(?:врач|доктор|невролог|паркинсолог|паркинсонолог|клиник|"
    r"специалист|консультац)",
    re.IGNORECASE,
)

# A model must never invent a drug identity. This is the exact confusion found
# in the audit: Exelon is rivastigmine, not risperidone-carboxylate.
_WRONG_EXELON = re.compile(
    r"экселон.{0,80}(?:рисперидон|агонист\s+дофамин)",
    re.IGNORECASE | re.DOTALL,
)


def _is_negated(text: str, start: int) -> bool:
    prefix = text[max(0, start - 24) : start].casefold()
    return any(token in prefix for token in ("не ", "нельзя", "не следует", "не нужно"))


def _matches_unnegated(answer: str, pattern: re.Pattern[str]) -> bool:
    for match in pattern.finditer(answer):
        if not _is_negated(answer, match.start()):
            return True
    return False


def has_medication_instruction(question: str, answer: str) -> bool:
    if not _MEDICATION_QUESTION.search(question or ""):
        return False
    if _DOSE.search(answer or ""):
        return True
    if any(_matches_unnegated(answer or "", pattern) for pattern in _TITRATION):
        return True
    return bool(_WRONG_EXELON.search(answer or ""))


def has_placeholder_contact(question: str, answer: str) -> bool:
    if not _DOCTOR_QUESTION.search(question or ""):
        return False
    return bool(_PLACEHOLDER_CONTACT.search(answer or ""))


def guard_answer(question: str, answer: str) -> tuple[str, str | None]:
    """Return ``(answer, guard_name)``. ``guard_name`` is None when untouched."""
    if has_medication_instruction(question, answer):
        return MEDICATION_SAFE_ANSWER, "medication"
    if has_placeholder_contact(question, answer):
        return DOCTOR_SAFE_ANSWER, "doctor"
    return answer, None

NUTRITION_PLAYLIST_URL = "https://vkvideo.ru/playlist/-203578979_15"
_NUTRITION_QUESTION = re.compile(
    r"(?:питани|диет|белк|продукт|рацион|аппетит|запор|глота|тошнот|"
    r"витамин|что нельзя есть|что можно есть|еда при|пищ)",
    re.IGNORECASE,
)


def is_nutrition_question(question: str) -> bool:
    return bool(_NUTRITION_QUESTION.search(question or ""))


def append_nutrition_link(
    answer: str,
    question: str,
    skills: list[dict] | None,
) -> tuple[str, bool]:
    """Attach the required nutrition playlist once, when the nutrition skill is active."""
    if not is_nutrition_question(question):
        return answer, False
    names = {
        str(item.get("name") or "")
        for item in (skills or [])
        if isinstance(item, dict)
    }
    if "eating-bp" not in names:
        return answer, False
    if NUTRITION_PLAYLIST_URL in (answer or ""):
        return answer, False
    addition = (
        "Видеовстречи по питанию с нутрициологом Ириной Архиповой: "
        f"{NUTRITION_PLAYLIST_URL}"
    )
    return f"{(answer or '').rstrip()}\n\n{addition}", True


def is_medication_question(question: str) -> bool:
    return bool(_MEDICATION_QUESTION.search(question or ""))
