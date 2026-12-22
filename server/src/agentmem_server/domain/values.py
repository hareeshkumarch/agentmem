from __future__ import annotations

import hashlib
import unicodedata
from datetime import UTC, date, datetime
from typing import Any

from agentmem_server.domain.enums import ValueType
from agentmem_server.domain.errors import ValidationFailedError

ScalarValue = str | float | bool


def fold(value: str) -> str:
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", value).casefold())


def _base(text: str) -> str:
    return unicodedata.normalize("NFD", text)[:1]


def find_folded(haystack: str, needle: str) -> list[tuple[int, int]]:
    target = fold(needle)
    if not target:
        return []
    first = _base(target)
    spans: list[tuple[int, int]] = []
    size = len(haystack)
    index = 0
    while index < size:
        if unicodedata.combining(haystack[index]) or _base(fold(haystack[index])) != first:
            index += 1
            continue
        end = index
        piece = ""
        while end < size and len(piece) < len(target):
            end += 1
            while end < size and unicodedata.combining(haystack[end]):
                end += 1
            piece = fold(haystack[index:end])
        if piece == target:
            spans.append((index, end))
            index = end
        else:
            index += 1
    return spans


UNSPACED_SCRIPTS = ((0x0E00, 0x0EFF), (0x1000, 0x109F), (0x1780, 0x17FF))


def joins_words(char: str) -> bool:
    if not char.isalnum():
        return False
    if unicodedata.east_asian_width(char) in {"W", "F"}:
        return False
    code = ord(char)
    return not any(low <= code <= high for low, high in UNSPACED_SCRIPTS)


def find_words(haystack: str, needle: str) -> list[tuple[int, int]]:
    trimmed = needle.strip()
    spans = find_folded(haystack, trimmed)
    if not spans:
        return []
    opens_word = joins_words(trimmed[0])
    closes_word = joins_words(trimmed[-1])
    kept: list[tuple[int, int]] = []
    for start, end in spans:
        if opens_word and start > 0 and joins_words(haystack[start - 1]):
            continue
        if closes_word and end < len(haystack) and joins_words(haystack[end]):
            continue
        kept.append((start, end))
    return kept


def normalize_text(value: str) -> str:
    return " ".join(fold(value).split())


def number_tokens(value: str) -> tuple[str, ...]:
    tokens = (token.strip(".,;:!?()[]{}'\"") for token in normalize_text(value).split())
    return tuple(sorted(token for token in tokens if any(char.isdigit() for char in token)))


def normalize_identifier(value: str) -> str:
    pieces: list[str] = []
    current: list[str] = []
    for char in fold(value.strip()):
        if char.isalnum():
            current.append(char)
        elif current:
            pieces.append("".join(current))
            current = []
    if current:
        pieces.append("".join(current))
    return "_".join(pieces)


def content_hash(*parts: str | None) -> str:
    digest = hashlib.sha256()
    for part in parts:
        encoded = (part or "").encode("utf-8")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
    return digest.hexdigest()


def stable_lock_key(*parts: str) -> int:
    digest = hashlib.blake2b("\x1f".join(parts).encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


def ensure_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValidationFailedError("timestamps must include a timezone offset")
    try:
        return value.astimezone(UTC)
    except OverflowError as exc:
        raise ValidationFailedError(f"{value.isoformat()} is outside the supported range of dates") from exc


def parse_date_value(raw: str) -> date:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        try:
            return datetime.fromisoformat(raw.strip()).date()
        except ValueError as exc:
            raise ValidationFailedError(f"not an ISO 8601 date: {raw!r}") from exc


def coerce_value(raw: Any, value_type: ValueType) -> ScalarValue:
    if value_type is ValueType.ENTITY:
        raise ValidationFailedError("entity objects are not scalar values")
    if value_type is ValueType.BOOLEAN:
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str) and normalize_text(raw) in {"true", "false"}:
            return normalize_text(raw) == "true"
        raise ValidationFailedError(f"not a boolean: {raw!r}")
    if value_type is ValueType.NUMBER:
        if isinstance(raw, bool):
            raise ValidationFailedError("a boolean is not a number")
        if isinstance(raw, int | float):
            return float(raw)
        if isinstance(raw, str):
            try:
                return float(raw.strip())
            except ValueError as exc:
                raise ValidationFailedError(f"not a number: {raw!r}") from exc
        raise ValidationFailedError(f"not a number: {raw!r}")
    if value_type is ValueType.DATE:
        if not isinstance(raw, str):
            raise ValidationFailedError(f"dates must be ISO 8601 strings: {raw!r}")
        return parse_date_value(raw).isoformat()
    if not isinstance(raw, str):
        raise ValidationFailedError(f"not a string: {raw!r}")
    stripped = raw.strip()
    if not stripped:
        raise ValidationFailedError("string values cannot be empty")
    return stripped


def infer_value_type(raw: Any) -> ValueType:
    if isinstance(raw, bool):
        return ValueType.BOOLEAN
    if isinstance(raw, int | float):
        return ValueType.NUMBER
    return ValueType.STRING


def value_key(value_type: ValueType, value: ScalarValue) -> tuple[str, str]:
    if value_type is ValueType.STRING and isinstance(value, str):
        return (value_type.value, normalize_text(value))
    if value_type is ValueType.NUMBER and isinstance(value, float):
        return (value_type.value, repr(value))
    if value_type is ValueType.BOOLEAN:
        return (value_type.value, "true" if value else "false")
    return (value_type.value, str(value))


def entity_key(entity_id: object) -> tuple[str, str]:
    return (ValueType.ENTITY.value, str(entity_id))


def display_value(value_type: ValueType, value: ScalarValue) -> str:
    if value_type is ValueType.BOOLEAN:
        return "yes" if value else "no"
    if value_type is ValueType.NUMBER and isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)
