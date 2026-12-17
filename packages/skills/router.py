"""Semantic domain-skill router on top of the shared embeddings model."""

from __future__ import annotations

import logging
import math
import os
import threading
from dataclasses import dataclass, field

from langchain_core.embeddings import Embeddings

from packages.skills.models import MatchedSkill, Skill

logger = logging.getLogger(__name__)

# Strong, deterministic intent words. They let an explicit doctor request work
# even when its embedding score is just below the calibrated threshold.
FIND_DOCTOR_MATCH_ANY = (
    "врач",
    "доктор",
    "невролог",
    "паркинсонолог",
    "паркинсолог",
    "паркинсологи",
    "паркинсонологи",
    "клиник",
    "список врачей",
    "контакты врача",
    "к кому из врачей",
    "где найти врача",
    "консультац",
    "обратиться к специалисту",
    "специалист по бп",
    "врач по бп",
)

# High-risk / high-boost skills must be activated by an explicit intent, not
# only by a near-threshold embedding match. Without this, questions about the
# disease itself pulled in the doctor directory and RLS instructions.
EXPLICIT_ONLY_SKILLS = frozenset({"find-doctor", "rls", "urinary"})
FIND_DOCTOR_AVOID_ANY = (
    "льгот",
    "юрид",
    "инвалид",
    "мсэ",
    "пособ",
    "выплат",
    "правов",
    "о фонде",
    "что говорят врачи",
    "мнение врачей",
    "врачи советуют",
    "врачи рекомендуют",
    "по словам врачей",
    "врачи при",
    "не нужен врач",
    "не нужен специалист",
    "психолог",
)


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def _norm(a: list[float]) -> float:
    return math.sqrt(sum(x * x for x in a)) or 1.0


def cosine(a: list[float], b: list[float]) -> float:
    return _dot(a, b) / (_norm(a) * _norm(b))


@dataclass
class StickySkillState:
    """In-process sticky domain skills per chat session."""

    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _by_session: dict[str, dict[str, int]] = field(default_factory=dict)

    def remaining(self, session_id: str) -> dict[str, int]:
        with self._lock:
            return dict(self._by_session.get(session_id, {}))

    def commit(self, session_id: str, matched: list[MatchedSkill]) -> None:
        """Refresh sticky counters for newly matched skills; decrement others."""
        with self._lock:
            current = dict(self._by_session.get(session_id, {}))
            hit_names = {item.skill.name for item in matched if not item.sticky}
            for item in matched:
                if item.sticky:
                    continue
                turns = max(0, int(item.skill.sticky_turns))
                if turns:
                    current[item.skill.name] = turns
            for name in list(current):
                if name in hit_names:
                    continue
                current[name] -= 1
                if current[name] <= 0:
                    del current[name]
            if current:
                self._by_session[session_id] = current
            else:
                self._by_session.pop(session_id, None)

    def clear(self, session_id: str) -> None:
        with self._lock:
            self._by_session.pop(session_id, None)


class SkillRouter:
    """Match a user question to enabled domain skills via example embeddings."""

    def __init__(
        self,
        embeddings: Embeddings,
        *,
        threshold: float | None = None,
        max_active: int | None = None,
        margin: float | None = None,
    ) -> None:
        self._embeddings = embeddings
        # e5-family embeddings have a high cosine baseline (~0.75–0.85 even for
        # unrelated text), so the GigaChat-oriented 0.42 threshold matches every
        # skill on every question. Keep a provider-specific default.
        provider = os.getenv("EMBEDDINGS_PROVIDER", "gigachat").lower()
        default_threshold = 0.86 if provider == "local" else 0.42
        if threshold is not None:
            self._threshold = threshold
        else:
            self._threshold = float(os.getenv("SKILLS_SCORE_THRESHOLD", str(default_threshold)))
            # A stale 0.42 from the GigaChat-era config activates all skills on
            # e5 embeddings. Clamp it instead of silently routing everything.
            if provider == "local" and self._threshold < 0.7:
                logger.warning(
                    "SKILLS_SCORE_THRESHOLD=%.2f is below the e5 baseline; using 0.86",
                    self._threshold,
                )
                self._threshold = 0.86
        self._margin = margin if margin is not None else float(
            os.getenv("SKILLS_SCORE_MARGIN", "0.04")
        )
        self._max_active = max_active if max_active is not None else int(
            os.getenv("SKILLS_MAX_ACTIVE", "2")
        )
        self._lock = threading.Lock()
        # tenant_id -> skill_id -> list[vector]
        self._cache: dict[int, dict[int, list[list[float]]]] = {}
        self._cache_rev: dict[int, int] = {}

    def invalidate(self, tenant_id: int) -> None:
        with self._lock:
            self._cache.pop(tenant_id, None)
            self._cache_rev.pop(tenant_id, None)

    def ensure_cached(self, tenant_id: int, skills: list[Skill], *, revision: int) -> None:
        with self._lock:
            if self._cache_rev.get(tenant_id) == revision and tenant_id in self._cache:
                return
        vectors: dict[int, list[list[float]]] = {}
        for skill in skills:
            if skill.skill_type != "domain" or not skill.enabled:
                continue
            texts = [ex.text for ex in skill.examples]
            if not texts:
                texts = [skill.description]
            vectors[skill.id] = self._embeddings.embed_documents(texts)
        with self._lock:
            self._cache[tenant_id] = vectors
            self._cache_rev[tenant_id] = revision

    def match(
        self,
        tenant_id: int,
        skills: list[Skill],
        question: str,
        *,
        sticky_names: dict[str, int] | None = None,
        revision: int = 0,
    ) -> list[MatchedSkill]:
        question = question.strip()
        if not question:
            return []

        domain = [s for s in skills if s.skill_type == "domain" and s.enabled]
        if not domain:
            return []

        self.ensure_cached(tenant_id, domain, revision=revision)
        with self._lock:
            cached = self._cache.get(tenant_id, {})

        query_vec = self._embeddings.embed_query(question)
        lowered = question.casefold()
        explicit_ids: set[int] = set()
        for skill in domain:
            if _avoid_any(skill, lowered):
                continue
            hints = _match_any(skill)
            if hints and any(hint.casefold() in lowered for hint in hints):
                explicit_ids.add(skill.id)

        scored: list[MatchedSkill] = []
        for skill in domain:
            if _avoid_any(skill, lowered):
                continue
            if skill.name in EXPLICIT_ONLY_SKILLS and skill.id not in explicit_ids:
                continue
            example_vecs = cached.get(skill.id) or []
            if not example_vecs:
                continue
            best = max(cosine(query_vec, vec) for vec in example_vecs)
            if best >= self._threshold:
                scored.append(MatchedSkill(skill=skill, score=best, sticky=False))

        # Explicit intent beats a marginal embedding score. Without this,
        # «Какие врачи есть в Москве?» (≈0.850) falls just below the e5 threshold.
        matched_ids = {item.skill.id for item in scored}
        for skill in domain:
            if _avoid_any(skill, lowered):
                continue
            if skill.id not in explicit_ids:
                continue
            if skill.id not in matched_ids:
                scored.append(MatchedSkill(skill=skill, score=self._threshold, sticky=False))

        if not scored:
            return []
        # A deterministic intent is stronger than a near-threshold semantic
        # neighbour. Without this, «Республика Адыгея» can pull in urinary
        # instructions just because e5 scores everything around 0.86.
        if explicit_ids:
            scored = [item for item in scored if item.skill.id in explicit_ids]
        best_score = max(item.score for item in scored)
        # Keep only skills close to the best match: a single question should not
        # activate every topic that happens to clear the threshold.
        scored = [item for item in scored if best_score - item.score <= self._margin]
        scored.sort(key=lambda item: (item.skill.priority, item.score), reverse=True)
        selected = scored[: self._max_active]
        selected_names = {item.skill.name for item in selected}

        sticky_names = sticky_names or {}
        by_name = {s.name: s for s in domain}
        for name, _remaining in sticky_names.items():
            if name in selected_names:
                continue
            skill = by_name.get(name)
            if skill is None:
                continue
            selected.append(MatchedSkill(skill=skill, score=0.0, sticky=True))

        selected.sort(key=lambda item: (item.skill.priority, item.score), reverse=True)
        return selected[: self._max_active]

    def example_scores(self, skills: list[Skill], question: str) -> dict[int, float]:
        """Max cosine between a question and each skill's examples (or description).

        Unlike ``match``, this also scores context skills: they are always
        active, so their match score says nothing about relevance, but their
        continuation chips still have to be ranked against domain chips.
        """
        question = question.strip()
        if not question:
            return {}

        texts_by_skill: dict[int, list[str]] = {}
        flat: list[str] = []
        for skill in skills:
            if not skill.enabled:
                continue
            texts = [example.text.strip() for example in skill.examples if example.text.strip()]
            if not texts:
                description = (skill.description or "").strip()
                texts = [description] if description else []
            if not texts:
                continue
            texts_by_skill[skill.id] = texts
            flat.extend(texts)
        if not flat:
            return {}

        query_vec = self._embeddings.embed_query(question)
        vectors = self._embeddings.embed_documents(flat)
        scores: dict[int, float] = {}
        offset = 0
        for skill_id, texts in texts_by_skill.items():
            window = vectors[offset : offset + len(texts)]
            scores[skill_id] = max(cosine(query_vec, vector) for vector in window)
            offset += len(texts)
        return scores


def _match_any(skill: Skill) -> tuple[str, ...]:
    configured: tuple[str, ...] = ()
    if isinstance(skill.config, dict):
        raw = skill.config.get("match_any")
        if isinstance(raw, list):
            configured = tuple(str(item).strip() for item in raw if str(item).strip())
    # Tenant configs may predate newer colloquial stems. Merge the built-in
    # doctor hints so "паркинсологи" and "консультация" work without a DB edit.
    if skill.skill_type == "domain" and skill.name == "find-doctor":
        return tuple(dict.fromkeys((*configured, *FIND_DOCTOR_MATCH_ANY)))
    return configured


def _avoid_any(skill: Skill, question: str) -> bool:
    terms: tuple[str, ...] = ()
    if isinstance(skill.config, dict) and "avoid_any" in skill.config:
        raw = skill.config.get("avoid_any")
        terms = tuple(str(item).strip() for item in raw or [] if str(item).strip())
    if skill.skill_type == "domain" and skill.name == "find-doctor":
        terms = tuple(dict.fromkeys((*terms, *FIND_DOCTOR_AVOID_ANY)))
    return any(term.casefold() in question for term in terms)


def enrich_search_query(base: str, matched: list[MatchedSkill]) -> str:
    hints: list[str] = []
    for item in matched:
        hints.extend(item.skill.query_hints[:3])
    if not hints:
        return base
    # Keep query compact for the embedder
    unique = list(dict.fromkeys(hints))[:6]
    return f"{base.strip()}\n{' '.join(unique)}"


def boost_documents(matched: list[MatchedSkill]) -> list[str]:
    names: list[str] = []
    for item in matched:
        names.extend(item.skill.retrieval_boost)
    return list(dict.fromkeys(names))


def _runtime_skill_body(skill: Skill) -> str:
    """Patch known stale seed texts without rewriting admin-edited rows.

    Existing tenants keep old skill bodies in SQLite. These narrow replacements
    reconcile conflicts with the global safety/format policy on deploy.
    """
    body = (skill.body or "").strip()
    if skill.name == "psiho-bp":
        body = body.replace(
            "Не ограничивайся одним вопросом — веди диалог.",
            "Достаточно одного уместного вопроса.",
        )
    elif skill.name == "medications":
        body = body.replace(
            "Если спрашивают про конкретную дозу, а в контексте нет общей схемы — направь к врачу.",
            "При вопросе о дозе, схеме, титрации, отмене или замене всегда направляй к врачу; "
            "не называй числовые дозы и не давай схем даже при наличии их в контексте.",
        )
    elif skill.name == "eating-bp":
        lines: list[str] = []
        for line in body.splitlines():
            if line.strip().startswith("- Каждый раз в диалоге о питании"):
                lines.append(
                    "- Ссылку на плейлист по питанию добавляет система; "
                    "не дублируй её, если она уже есть."
                )
            else:
                lines.append(line)
        body = "\n".join(lines)
    return body


def merge_skill_instructions(base_prompt: str, matched: list[MatchedSkill]) -> str:
    active = [item for item in matched if item.skill.body.strip()]
    if not active:
        return base_prompt
    # Context policies go last: they are cross-cutting formatting/dialogue rules
    # and must not be overridden by a topic skill's short format section.
    domain = [item for item in active if item.skill.skill_type != "context"]
    context = [item for item in active if item.skill.skill_type == "context"]
    active = [*domain, *context]
    blocks = [base_prompt.rstrip(), "", "## Активные навыки", ""]
    for item in active:
        skill = item.skill
        blocks.append(f"### {skill.title}")
        blocks.append(_runtime_skill_body(skill))
        blocks.append("")
    return "\n".join(blocks).rstrip() + "\n"


def followup_suggestions(
    matched: list[MatchedSkill],
    *,
    asked: str,
    limit: int | None = None,
) -> list[str]:
    """Chip texts after an answer: only explicit ``config.suggestions``.

    Router examples describe questions that must activate a skill; they are not
    continuation questions. When no skill carries explicit suggestions, the
    caller generates chips from the dialogue context instead.
    """
    if limit is None:
        limit = int(os.getenv("SKILLS_SUGGESTION_COUNT", "3") or "3")
    limit = max(0, min(limit, 6))
    if not matched or limit == 0:
        return []

    asked_norm = " ".join(asked.strip().lower().split())
    seen: set[str] = {asked_norm} if asked_norm else set()
    out: list[str] = []

    for item in matched:
        cfg = item.skill.config if isinstance(item.skill.config, dict) else {}
        raw = cfg.get("suggestions")
        if not isinstance(raw, list):
            continue
        for value in raw:
            text = str(value).strip()
            key = " ".join(text.lower().split())
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(text)
            if len(out) >= limit:
                return out
    return out
