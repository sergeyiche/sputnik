"""Detailed onboarding guide for the sandbox, rendered to PDF.

Uses fpdf2 with DejaVu fonts (installed in the API image via
fonts-dejavu-core) so Cyrillic renders correctly.
"""

from __future__ import annotations

import os
from pathlib import Path

from fpdf import FPDF

_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/dejavu",
    "/usr/local/share/fonts/truetype/dejavu",
    "/usr/share/fonts/dejavu-core",
)
_REGULAR = ("DejaVuSans.ttf",)
_BOLD = ("DejaVuSans-Bold.ttf",)


class SandboxPdfError(RuntimeError):
    pass


def _find_font(name: str) -> str | None:
    for base in _FONT_CANDIDATES:
        path = Path(base) / name
        if path.is_file():
            return str(path)
    return None


def _add_fonts(pdf: FPDF) -> None:
    regular = _find_font("DejaVuSans.ttf")
    bold = _find_font("DejaVuSans-Bold.ttf")
    if regular is None or bold is None:
        raise SandboxPdfError(
            "Шрифт DejaVu не найден: установите fonts-dejavu-core и перезапустите API"
        )
    pdf.add_font("DejaVu", "", regular)
    pdf.add_font("DejaVu", "B", bold)


def _heading(pdf: FPDF, text: str) -> None:
    pdf.ln(2)
    pdf.set_font("DejaVu", "B", 12)
    pdf.multi_cell(0, 6.5, text, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)


def _body(pdf: FPDF, text: str) -> None:
    pdf.set_font("DejaVu", "", 10)
    pdf.multi_cell(0, 5.2, text, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1.2)


def _bullet(pdf: FPDF, text: str) -> None:
    pdf.set_font("DejaVu", "", 10)
    pdf.multi_cell(0, 5.2, f"•  {text}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(0.6)


def build_sandbox_guide_pdf(
    *,
    email: str,
    password: str,
    site_url: str,
    admin_url: str,
) -> bytes:
    """Render the detailed assistant-setup guide for one sandbox grant."""
    pdf = FPDF(format="A4")
    pdf.set_author("Команда платформы «Спутник»")
    pdf.set_title("Спутник — инструкция по настройке ИИ-ассистента в песочнице")
    _add_fonts(pdf)
    pdf.add_page()
    pdf.set_font("DejaVu", "B", 17)
    pdf.multi_cell(0, 9, "«Спутник» — инструкция по настройке ИИ-ассистента", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("DejaVu", "", 11)
    pdf.multi_cell(0, 6, "Подробная инструкция к письму с доступом в песочницу", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    _heading(pdf, "1. Что это такое")
    _body(
        pdf,
        "Для вас подготовлена песочница платформы «Спутник» — отдельный "
        "демонстрационный кабинет, в котором можно попробовать всё, что умеет "
        "ИИ-ассистент, ничего не сломав. Кабинет заполнен примером из проекта "
        "Oracool: ассистент по болезни Паркинсона отвечает по базе знаний о "
        "симптомах, лечении, упражнениях, правах и поддержке и не заменяет "
        "консультацию врача. Вы можете менять промпт, базу знаний, навыки и "
        "виджет — по запросу песочница восстанавливается к исходному состоянию.",
    )

    _heading(pdf, "2. Доступ")
    _bullet(pdf, f"Админ-панель: {admin_url}")
    _bullet(pdf, f"Логин (email): {email}")
    _bullet(pdf, f"Пароль: {password}")
    _bullet(pdf, f"Демо-сайт с виджетом: {site_url}")

    _heading(pdf, "3. Быстрый старт — 5 минут")
    _bullet(pdf, f"Откройте {site_url} и задайте ассистенту вопрос, например: «Что такое болезнь Паркинсона?». Виджет — кнопка справа внизу страницы.")
    _bullet(pdf, f"Войдите в админ-панель {admin_url} с логином и паролем из письма.")
    _bullet(pdf, "Откройте вкладку «Промпт», поменяйте одну фразу в системном промпте и сохраните.")
    _bullet(pdf, "Вернитесь на демо-сайт и убедитесь, что ассистент отвечает по-новому.")

    _heading(pdf, "4. Вкладки кабинета")
    _bullet(
        pdf,
        "«База знаний» — готовые тексты, по которым ассистент отвечает. "
        "Демо-материалы о болезни Паркинсона можно удалять и заменять своими.",
    )
    _bullet(
        pdf,
        "«Импорт» — загрузка ваших документов (PDF, DOCX, XLSX, TXT, до 50 МБ). "
        "Загрузите файл, нажмите «Конвертировать», затем «Импортировать в базу».",
    )
    _bullet(
        pdf,
        "«Промпт» — системный промпт: роль, тон, границы ответов. Каждое "
        "сохранение создаёт версию; к прежней версии можно вернуться в один клик.",
    )
    _bullet(
        pdf,
        "«Вопросы» — стартовые вопросы-подсказки, которые виджет показывает в "
        "начале диалога (не больше трёх случайных).",
    )
    _bullet(
        pdf,
        "«Навыки» — готовые сценарии (например, поиск врача). Их можно включать, "
        "выключать и создавать собственные.",
    )
    _bullet(
        pdf,
        "«Виджет» — название, описание, цвет, приветствие, дисклеймер, положение "
        "на странице. Здесь же код вставки виджета на ваш сайт.",
    )
    _bullet(
        pdf,
        "«Сессии» — переписка посетителей с ассистентом и источники ответов.",
    )

    _heading(pdf, "5. Как проверить результат")
    _body(
        pdf,
        f"Демо-сайт {site_url} показывает ассистента ровно так, как его видят "
        "посетители: та же база знаний, тот же промпт и оформление, что настроены "
        "в кабинете. Поменяйте настройку — и через пару минут проверьте на "
        "демо-сайте; кэш обновляется автоматически.",
    )

    _heading(pdf, "6. Правила песочницы")
    _bullet(pdf, "Можно менять всё: промпт, базу знаний, навыки, вопросы, виджет.")
    _bullet(pdf, "Данные песочницы восстанавливаются к исходному состоянию из консоли платформы — в том числе перед передачей доступа следующему заявителю.")
    _bullet(pdf, "Не загружайте персональные данные пациентов, медицинские документы и другую чувствительную информацию.")
    _bullet(pdf, "Ассистент даёт справочные ответы и не заменяет консультацию врача.")

    _heading(pdf, "7. Вопросы и поддержка")
    _body(
        pdf,
        "Напишите нам на privet@spootnik.online — поможем с настройкой ассистента "
        "и ответим на вопросы о подключении.",
    )
    return bytes(pdf.output())
