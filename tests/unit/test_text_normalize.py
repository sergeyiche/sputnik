"""Smart normalization: no broken words, no sentence fragments at chunk edges."""

from __future__ import annotations

import re
from pathlib import Path

from packages.etl.ingest import prepare_chunks
from packages.etl.text_normalize import normalize_document_text, split_text_smart


def test_joins_hyphenated_line_break() -> None:
    raw = "Иногда тремор проявляется в т.н. внутреннем дро-\nжании. Заметна также дрожь."
    normalized = normalize_document_text(raw)
    assert "внутреннем дрожании. Заметна" in normalized
    assert "дро- жании" not in normalized


def test_keeps_hyphen_in_proper_compound() -> None:
    assert "Санкт-Петербург" in normalize_document_text("Санкт-\nПетербург")
    # Long prefixes are usually real compounds, not PDF hyphenation.
    assert "бета-адренергический" in normalize_document_text("бета-\nадренергический")


def test_corpus_word_repairs_long_hyphenated_break() -> None:
    # «повтор-» is a long word, but «повторном» occurs intact in the corpus.
    assert normalize_document_text("повтор-\nном движении") == "повтор-ном движении"
    assert (
        normalize_document_text("повтор-\nном движении", {"повторном"})
        == "повторном движении"
    )


def test_joins_soft_wraps_but_keeps_paragraphs() -> None:
    raw = "Первый абзац\nпродолжается.\n\nВторой абзац\nтоже продолжается."
    assert normalize_document_text(raw) == "Первый абзац продолжается.\n\nВторой абзац тоже продолжается."


def test_drops_page_markers_but_keeps_headings_and_lists() -> None:
    raw = "--- Page 9 ---\n# Заголовок\n- первый пункт\n  продолжение пункта\n- второй пункт"
    normalized = normalize_document_text(raw)
    assert "--- Page 9 ---" not in normalized
    assert "# Заголовок" in normalized
    assert "- первый пункт продолжение пункта" in normalized
    assert "- второй пункт" in normalized


def test_normalizes_nbsp_and_soft_hyphen() -> None:
    assert normalize_document_text("а\xa0б\u00adв") == "а бв"


def test_repairs_spaces_inside_pdf_words() -> None:
    words = {"галлюцинации", "гипофония"}
    assert normalize_document_text("Г аллюцинации – видения", words) == "Галлюцинации – видения"
    assert normalize_document_text("Гипо ф ония – ослабление речи", words) == "Гипофония – ослабление речи"
    # Common one-letter prepositions are never merged.
    assert normalize_document_text("в селе – дом", {"вселе"}) == "в селе – дом"


def test_splitter_keeps_sentences_whole() -> None:
    text = " ".join(
        [
            "Первое предложение про паркинсона.",
            "Второе предложение про леводопу.",
            "Третье предложение про реабилитацию.",
            "Четвёртое предложение про сон.",
        ]
    )
    chunks = split_text_smart(text, chunk_size=70, chunk_overlap=20)
    assert chunks
    assert all(len(chunk) <= 70 for chunk in chunks)
    assert all(re.search(r"[.!?…]$", chunk) for chunk in chunks)
    assert all(not chunk.startswith(("жение", "допу", "билитацию")) for chunk in chunks)


def test_splitter_does_not_start_with_a_word_fragment() -> None:
    text = "Очень длинное предложение " + "слово " * 30 + "закончилось."
    chunks = split_text_smart(text, chunk_size=80, chunk_overlap=20)
    assert chunks
    for chunk in chunks:
        assert not chunk.startswith("лово ")
        assert not chunk.rstrip().endswith("-")


def test_prepare_chunks_uses_per_document_indices(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text(
        "Первое предложение.\nВторое предложение.\n\nТретье предложение.",
        encoding="utf-8",
    )
    (tmp_path / "b.txt").write_text("Ещё один документ.", encoding="utf-8")
    prepared = prepare_chunks(tmp_path)
    assert prepared.document_count == 2
    by_source: dict[str, list[dict]] = {}
    for metadata in prepared.metadatas:
        by_source.setdefault(metadata["source"], []).append(metadata)
    assert set(by_source) == {"a.txt", "b.txt"}
    for items in by_source.values():
        assert [item["chunk_index"] for item in items] == list(range(len(items)))
    assert all("дро-\n" not in text for text in prepared.texts)
