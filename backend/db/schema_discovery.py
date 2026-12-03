"""Read-only schema discovery helpers for sampled MongoDB documents."""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from bson import ObjectId

_TEXT_FIELD_NAMES = {
    "article",
    "body",
    "content",
    "description",
    "message",
    "summary",
    "text",
    "tweet",
}
_NON_TEXT_FIELD_NAMES = {
    "_id",
    "id",
    "url",
    "link",
    "media_urls",
    "username",
    "domain",
    "lang",
    "language",
    "country_iso",
    "published_date",
    "timestamp",
    "date",
    "created_at",
}
_MAX_NESTING_DEPTH = 100


@dataclass
class _FieldObservation:
    observed_types: set[str] = field(default_factory=set)
    documents_containing: int = 0
    sample_value: Optional[str] = None
    string_values: list[str] = field(default_factory=list)


def discover_schema(
    documents: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Describe fields found across sampled documents, including nested paths."""
    observations: dict[str, _FieldObservation] = {}

    for document in documents:
        present_paths: set[str] = set()
        pending: list[tuple[Any, str, int]] = [(document, "", 0)]

        while pending:
            current, parent_path, depth = pending.pop()
            if depth > _MAX_NESTING_DEPTH:
                continue

            if isinstance(current, Mapping):
                for key, value in current.items():
                    path = f"{parent_path}.{key}" if parent_path else str(key)
                    observation = observations.setdefault(path, _FieldObservation())
                    observation.observed_types.add(_data_type(value))
                    if path not in present_paths:
                        observation.documents_containing += 1
                        present_paths.add(path)

                    if observation.sample_value is None:
                        observation.sample_value = _safe_preview(value)
                    if isinstance(value, str) and value.strip():
                        observation.string_values.append(value.strip())

                    if isinstance(value, (Mapping, list, tuple)):
                        pending.append((value, path, depth + 1))
            elif isinstance(current, (list, tuple)):
                for value in current:
                    if isinstance(value, (Mapping, list, tuple)):
                        pending.append((value, parent_path, depth + 1))

    result = []
    for path, observation in observations.items():
        result.append({
            "path": path,
            "observedTypes": sorted(observation.observed_types),
            "documentsContainingField": observation.documents_containing,
            "isTextField": _is_plausible_text(path, observation.string_values),
            "sampleValue": observation.sample_value,
        })
    return result


def _data_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "double"
    if isinstance(value, Decimal):
        return "decimal"
    if isinstance(value, ObjectId):
        return "objectId"
    if isinstance(value, (datetime, date)):
        return "date"
    if isinstance(value, (bytes, bytearray)):
        return "binary"
    if isinstance(value, Mapping):
        return "object"
    if isinstance(value, (list, tuple)):
        return "array"
    return type(value).__name__


def _safe_preview(value: Any) -> Optional[str]:
    if isinstance(value, str):
        text = value.strip()
        return text[:120] + ("..." if len(text) > 120 else "") if text else None
    if value is None:
        return "null"
    if isinstance(value, (bool, int, float, Decimal, ObjectId)):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return f"Object ({len(value)} fields)"
    if isinstance(value, (list, tuple)):
        return f"Array ({len(value)} items)"
    if isinstance(value, (bytes, bytearray)):
        return f"Binary ({len(value)} bytes)"
    return None


def _is_plausible_text(path: str, values: list[str]) -> bool:
    leaf_name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", path.rsplit(".", 1)[-1]).lower()
    if path == "_id" or leaf_name in _NON_TEXT_FIELD_NAMES:
        return False
    name_hint = leaf_name in _TEXT_FIELD_NAMES

    for value in values:
        text = value.strip()
        if text.lower().startswith(("http://", "https://")):
            continue
        words = re.findall(r"[^\W_]+", text, flags=re.UNICODE)
        non_whitespace = [character for character in text if not character.isspace()]
        letter_ratio = (
            sum(character.isalpha() for character in non_whitespace)
            / max(1, len(non_whitespace))
        )
        min_words = 3 if name_hint else 5
        min_length = 16 if name_hint else 32
        if len(words) >= min_words and len(text) >= min_length and letter_ratio >= 0.55:
            return True
    return False


def select_best_text_field(field_metadata: list[dict[str, Any]]) -> str:
    """Pick the highest-signal text field from discovered schema metadata."""
    candidates = [f for f in field_metadata if f.get("isTextField")]
    if not candidates:
        return ""

    def _rank(field: dict[str, Any]) -> tuple[int, int, int]:
        path = field.get("path", "")
        leaf = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", path.rsplit(".", 1)[-1]).lower()
        priority = 2 if leaf in {"text", "content", "body", "article", "summary"} else (1 if leaf in _TEXT_FIELD_NAMES else 0)
        docs_count = int(field.get("documentsContainingField", 0))
        sample_len = len(str(field.get("sampleValue") or ""))
        return (priority, docs_count, sample_len)

    best = max(candidates, key=_rank)
    return str(best.get("path", ""))
