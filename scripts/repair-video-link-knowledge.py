#!/usr/bin/env python3
"""Replace the corrupted PDF-converted VK playlist list with clean links.

Tenant knowledge is gitignored and must be repaired separately from code
deploy. The script backs up the current file, writes the clean list, and prints
the reindex reminder. It does not touch the database or Chroma.
"""

from __future__ import annotations

import argparse
import shutil
from datetime import UTC, datetime
from pathlib import Path

TARGET = "ссылки на папки с видеозаписями специалистов в ВК.txt"

CLEAN = """# source-file: ссылки на папки с видеозаписями специалистов в ВК.pdf
# source-format: pdf
# converted-at: 2026-12-10T10:43:31.331897+00:00

Полезные видеоматериалы и плейлисты ВКонтакте для пациентов с болезнью Паркинсона и их близких.

В тексте ниже слово «папка» в VK означает плейлист. Ссылки можно рекомендовать пациентам и близким в зависимости от темы.

1. Специалисты в прямом эфире (Ликбез для пациентов)
   Для тех, кто хочет понять механизмы болезни, разобраться в лечении и препаратах, узнать мнение ведущих экспертов. В папке собраны эфиры по темам лечения, симптомов, генетики, психологии, ухода за близкими и путешествий при БП.
   Ведущие — специалисты и эксперты в прямом эфире. Ликбез для пациентов и их близких.
   https://vkvideo.ru/playlist/-203578979_14

2. Эрготерапия
   Для тех, кто хочет адаптировать быт, сделать дом безопасным и научиться справляться с повседневными задачами. В папке собраны занятия по правильному вставанию, позе, одеванию, обустройству пространства, действиям при замираниях.
   Ведущая — эрготерапевт Наталья Фатьянова. Адаптация быта и безопасность дома.
   https://vkvideo.ru/playlist/-203578979_11

3. Логопедия и Су-Джок
   Для тех, у кого есть проблемы с речью, голосом, мимикой или тремором рук. В папке собраны упражнения на артикуляцию, дыхание, постановку голоса, а также техники Су-Джок для снятия напряжения.
   Ведущая — логопед Венера Ильясова. Постановка голоса и техники Су-Джок.
   https://vkvideo.ru/playlist/-203578979_7

4. Нутрициология
   Для тех, кто хочет разобраться в питании, совместимости еды и лекарств, поддержании веса. В папке собраны полноценные встречи по нутрициологии при болезни Паркинсона.
   Ведущая — врач-диетолог Ирина Архипова. Цикл из трёх встреч по питанию при БП.
   https://vkvideo.ru/playlist/-203578979_15

5. Зарядка с Геннадием
   Для тех, кто хочет заниматься спортом, поддерживать физический тонус и делать простые упражнения дома. В папке собраны полноценные занятия по зарядке и спортивной активности.
   Ведущий — спортсмен «Команды Мечты» Геннадий Копылов. Простые упражнения для дома.
   https://vkvideo.ru/playlist/-203578979_9

6. Йога с Ольгой
   Для тех, кто хочет мягко заниматься адаптивной йогой, работать с телом, спортом и дыханием, снять напряжение. В папке собраны полноценные занятия по адаптированной йоге и дыхательным практикам.
   Ведущая — инструктор Ольга Толмачёва. Адаптированная йога и дыхательные практики.
   https://vkvideo.ru/playlist/-203578979_8

7. Соревнования и события на Играх Паркинсона
   Для тех, кто хочет узнать больше о команде мечты, мотивации и вдохновении. В папке собраны записи спортивных событий и соревнований с людьми с болезнью Паркинсона, зарядка на форумах и другие события.
   Записи с «Игр Паркинсона». Вдохновение и мотивация для пациентов.
   https://vkvideo.ru/playlist/-203578979_13
"""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "knowledge_dir",
        nargs="?",
        default="data/tenants/parkinson/knowledge",
        help="tenant knowledge directory (default: data/tenants/parkinson/knowledge)",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    target = Path(args.knowledge_dir) / TARGET
    if args.dry_run:
        print(f"Would rewrite {target}")
        return 0
    if not target.parent.is_dir():
        raise SystemExit(f"Knowledge directory not found: {target.parent}")
    if target.exists():
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        backup_dir = target.parent.parent / "knowledge_backups" / stamp
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / target.name
        shutil.copy2(target, backup)
        print(f"Backup: {backup}")
    target.write_text(CLEAN, encoding="utf-8")
    print(f"Written: {target}")
    print("Next: reindex the tenant knowledge and verify all seven VK links.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
