"""Profile updater: JSON validation, quote provenance, digest."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from packages.care.profile import ProfileUpdater, build_digest
from packages.care.store import CareStore
from packages.dialogue.store import DialogueStore
from packages.platform.store import PlatformStore


class _Response:
    def __init__(self, content: str) -> None:
        self.content = content


class _LLM:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def invoke(self, _messages):
        return _Response(json.dumps(self.payload, ensure_ascii=False))


@pytest.fixture()
def profile_env(tmp_path: Path):
    db = tmp_path / "platform.db"
    platform = PlatformStore(db)
    tenant = platform.register(slug="acme", name="Acme", email="info@acme.org", password="secret123")
    platform.approve(tenant.id, prompt_path=str(tmp_path / "prompt.md"))
    dialogue = DialogueStore(db)
    care = CareStore(db)
    sid = dialogue.record_exchange(
        "care-profile-0001",
        tenant_id=tenant.id,
        user_text="Меня зовут Анна. Ухаживаю за мужем, ему 68, диагноз 4 года. Очень тревожно из-за падений.",
        answer_text="Понял вас.",
        sources=[],
        topic="уход",
    )
    profile = care.create_profile(tenant.id, name="Анна", role="caregiver")
    care.link_session(profile.id, sid, tenant_id=tenant.id)
    care.add_consent(
        profile.id,
        tenant_id=tenant.id,
        scope="profile_storage",
        granted=True,
        text_version="care-v1",
        source="test",
    )
    return tenant, dialogue, care, profile, sid


def test_profile_updater_saves_valid_facts_and_rejects_hallucinations(profile_env) -> None:
    tenant, dialogue, care, profile, sid = profile_env
    llm = _LLM(
        {
            "no_changes": False,
            "summary": "Анна ухаживает за мужем с БП, тревожится из-за падений.",
            "sections": {
                "identity": {"name": "Анна", "role": "caregiver"},
                "emotional": {"mood": "тревога"},
            },
            "facts": [
                {
                    "key": "mood.current",
                    "value": "тревога",
                    "confidence": 0.9,
                    "quote": "Очень тревожно из-за падений",
                },
                {
                    "key": "case.stage",
                    "value": "4 года",
                    "confidence": 0.8,
                    "quote": "выдуманная цитата",
                },
            ],
            "open_topics": [{"topic": "упражнения", "question": "как делать дома"}],
        }
    )
    updater = ProfileUpdater(care=care, dialogue=dialogue, llm=llm)
    version = updater.update(tenant_id=tenant.id, session_id=sid)
    assert version == 1
    saved = care.get_profile(profile.id, tenant_id=tenant.id)
    assert saved is not None and saved.card_version == 1
    card = json.loads(saved.card_json)
    assert "Анна" in card["case"]["summary"]
    facts = care.profile_facts(profile.id, tenant_id=tenant.id)
    assert [item["key"] for item in facts] == ["mood.current"]
    digest = build_digest(saved.card_json, facts)
    assert "Анна" in digest
    assert "тревога" in digest


def test_profile_updater_requires_consent(profile_env) -> None:
    tenant, dialogue, care, profile, sid = profile_env
    care.add_consent(
        profile.id,
        tenant_id=tenant.id,
        scope="profile_storage",
        granted=False,
        text_version="care-v1",
        source="test",
    )
    updater = ProfileUpdater(care=care, dialogue=dialogue, llm=_LLM({"no_changes": False, "summary": "x"}))
    assert updater.update(tenant_id=tenant.id, session_id=sid) == 0
