#!/usr/bin/env python3
"""Create/update the help tenant's onboarding (contact-request) skill.

The workflow engine finds the skill by the name ``contact-request``; the title
and config differ for help: it collects an organization's contact and sends the
summary to ``privet@spootnik.online``.  The same skill works from the widget,
MAX, VK and email because the workflow runs in the shared answer pipeline.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from apps.api.app.config import settings  # noqa: E402
from packages.platform.store import PlatformStore  # noqa: E402
from packages.skills.seeds import HELP_WORKFLOW_SKILLS  # noqa: E402


def main() -> int:
    db_path = Path(settings.platform_db_path or ROOT / "data/platform/platform.db")
    if not db_path.exists():
        raise SystemExit(f"platform DB not found: {db_path}")
    store = PlatformStore(db_path)
    tenant = store.get_by_slug("help")
    if tenant is None:
        raise SystemExit("tenant 'help' not found")
    payload = HELP_WORKFLOW_SKILLS[0]
    existing = next(
        (skill for skill in store.list_skills(tenant.id) if skill.name == payload["name"]),
        None,
    )
    if existing is None:
        skill = store.create_skill(tenant.id, payload)
        print(f"created skill {skill.id} {skill.name} for {tenant.slug}")
    else:
        skill = store.update_skill(tenant.id, existing.id, payload)
        print(f"updated skill {skill.id} {skill.name} for {tenant.slug}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
