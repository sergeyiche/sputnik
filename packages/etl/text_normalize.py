"""Normalise converted knowledge text and split it without broken sentences.

PDF/DOCX conversion keeps hard line wraps every ~60 characters and often
hyphenates words at the line end. Splitting such text on newlines produces
chunks like ``дро-`` / ``жании``. The normaliser joins soft wraps and the
splitter packs whole sentences into chunks with sentence-level overlap.
"""

from __future__ import annotations

import re

_PAGE = re.compile(r"^\s*-{2,}\s*(?:page|страница)\s*\d+\s*-{2,}\s*$", re.IGNORECASE)
_SHEET = re.compile(r"^\s*-{2,}\s*sheet\s*:.*-{2,}\s*$", re.IGNORECASE)
_HEADING = re.compile(r"^\s*#{1,6}\s+")
_LIST = re.compile(r"^\s*(?:[-–—•*]\s+|\d+[.)]\s+)")
_TABLE = re.compile(r"^\s*\|")
_FENCE = re.compile(r"^\s*```")
_TERMINAL = re.compile(r"[.!?…](?:[\"'»)\]]*)$")
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?…])\s+(?=[А-ЯЁA-Z«\"(])")
_PUNCT_START = re.compile(r"^[,.;:!?…)\]»]")
_SPACES = re.compile(r"[ \t]+")
_SPACE_BEFORE_PUNCT = re.compile(r"\s+([,.;:!?])")
_WORD = re.compile(r"[А-Яа-яЁёA-Za-z]{4,}")
_NEXT_WORD = re.compile(r"[А-Яа-яЁёA-Za-z]+")
_ALPHA = re.compile(r"^[А-Яа-яЁёA-Za-z]+$")
_SAFE_SINGLE = {"в", "к", "с", "у", "о", "а", "и", "я"}


def _is_heading(line: str) -> bool:
    text = line.strip()
    if not text or _TERMINAL.search(text):
        return False
    if _HEADING.match(text):
        return True
    if len(text) > 80:
        return False
    letters = [char for char in text if char.isalpha()]
    return len(letters) >= 3 and all(char.isupper() for char in letters)


def _join_wrapped(previous: str, line: str, known_words: set[str] | None = None) -> str:
    """Join two soft-wrapped lines, repairing end-of-line hyphenation."""
    previous = previous.rstrip()
    line = line.strip()
    if not previous:
        return line
    if previous.endswith("-"):
        stem = previous[:-1].rstrip()
        last_word = stem.split()[-1] if stem.split() else ""
        next_word = _NEXT_WORD.match(line)
        combined = (last_word + (next_word.group(0) if next_word else "")).casefold()
        # A word seen intact elsewhere in the corpus is almost certainly a
        # hyphenated line break, not a real compound.
        if known_words and combined in known_words:
            return stem + line
        # «дро-» + «жании» -> «дрожании»; «Санкт-» + «Петербург» -> «Санкт-Петербург».
        if line[:1].isupper() or len(last_word) > 3:
            return previous + line
        return stem + line
    if _PUNCT_START.match(line):
        return previous + line
    return f"{previous} {line}"


def normalize_document_text(text: str, known_words: set[str] | None = None) -> str:
    """Join soft line wraps while keeping paragraphs, headings, lists and code."""
    if not text:
        return ""
    text = (
        text.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\xa0", " ")
        .replace("\u00ad", "")
    )
    lines = text.split("\n")
    blocks: list[str] = []
    current: str | None = None
    in_code = False
    code: list[str] = []

    def flush() -> None:
        nonlocal current
        if current:
            blocks.append(current.strip())
        current = None

    for raw in lines:
        line = raw.rstrip()
        if in_code:
            code.append(line)
            if _FENCE.match(line):
                blocks.append("\n".join(code))
                code = []
                in_code = False
            continue
        if _FENCE.match(line):
            flush()
            in_code = True
            code = [line]
            continue
        if not line.strip():
            flush()
            continue
        stripped = _SPACES.sub(" ", line.strip())
        stripped = _repair_spaced_fragments(stripped, known_words)
        if _PAGE.fullmatch(stripped) or _SHEET.fullmatch(stripped):
            # Page/sheet markers are converter metadata, not answer content.
            flush()
            continue
        if _HEADING.match(stripped) or _is_heading(stripped):
            flush()
            blocks.append(stripped)
            continue
        if _TABLE.match(stripped):
            flush()
            blocks.append(stripped)
            continue
        if _LIST.match(stripped):
            flush()
            current = stripped
            continue
        if current is None:
            current = stripped
        else:
            current = _join_wrapped(current, stripped, known_words)

    if in_code and code:
        blocks.append("\n".join(code))
    flush()
    result = "\n\n".join(block for block in blocks if block.strip())
    result = _SPACES.sub(" ", result)
    result = _SPACE_BEFORE_PUNCT.sub(r"\1", result)
    return result.strip()


def _repair_spaced_fragments(line: str, known_words: set[str] | None) -> str:
    """Repair PDF extraction like «Г аллюцинации» / «Гипо ф ония»."""
    if not known_words or " " not in line:
        return line
    tokens = line.split(" ")
    if not any(token.casefold() not in _SAFE_SINGLE and len(token) == 1 for token in tokens):
        return line
    changed = True
    while changed:
        changed = False
        merged: list[str] = []
        index = 0
        while index < len(tokens):
            for size in (3, 2):
                parts = tokens[index : index + size]
                if len(parts) < size or not all(_ALPHA.match(part) for part in parts):
                    continue
                single_letters = [part for part in parts if len(part) == 1]
                if not single_letters or any(part.casefold() in _SAFE_SINGLE for part in single_letters):
                    continue
                combined = "".join(parts)
                if combined.casefold() in known_words:
                    merged.append(combined)
                    index += size
                    changed = True
                    break
            else:
                merged.append(tokens[index])
                index += 1
        tokens = merged
    return " ".join(tokens)


def document_vocabulary(texts: list[str]) -> set[str]:
    """Lower-cased words seen in the corpus, used to resolve line-end hyphens."""
    words: set[str] = set()
    for text in texts:
        words.update(match.group(0).casefold() for match in _WORD.finditer(text))
    return words


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_BOUNDARY.split(text) if part.strip()]


def _split_long_unit(unit: str, chunk_size: int) -> list[str]:
    if len(unit) <= chunk_size:
        return [unit]
    pieces: list[str] = []
    current = ""
    for word in unit.split():
        if len(word) > chunk_size:
            if current:
                pieces.append(current)
                current = ""
            pieces.extend(word[index : index + chunk_size] for index in range(0, len(word), chunk_size))
            continue
        candidate = f"{current} {word}".strip()
        if current and len(candidate) > chunk_size:
            pieces.append(current)
            current = word
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces


def split_text_smart(text: str, *, chunk_size: int = 800, chunk_overlap: int = 120) -> list[str]:
    """Pack whole sentences (and whole words) into chunks with sentence overlap."""
    if not text.strip():
        return []
    chunk_size = max(1, int(chunk_size))
    chunk_overlap = max(0, min(int(chunk_overlap), chunk_size - 1))

    units: list[str] = []
    for block in text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        if "\n" in block:
            units.extend(line.strip() for line in block.splitlines() if line.strip())
        else:
            units.extend(_sentences(block))

    pieces: list[str] = []
    for unit in units:
        pieces.extend(_split_long_unit(unit, chunk_size))

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    def flush() -> None:
        nonlocal current, current_len
        if not current:
            return
        chunks.append(" ".join(current).strip())
        tail: list[str] = []
        tail_len = 0
        for unit in reversed(current):
            addition = len(unit) + (1 if tail else 0)
            if tail_len + addition > chunk_overlap:
                break
            tail.insert(0, unit)
            tail_len += addition
        if len(tail) == len(current):
            tail = tail[1:]
        current = tail
        current_len = sum(len(unit) + 1 for unit in current) - 1 if current else 0

    for piece in pieces:
        addition = len(piece) + (1 if current else 0)
        if current and current_len + addition > chunk_size:
            flush()
            addition = len(piece) + (1 if current else 0)
            if current and current_len + addition > chunk_size:
                current = []
                current_len = 0
                addition = len(piece)
        current.append(piece)
        current_len += addition
    flush()
    return [chunk for chunk in chunks if chunk]
