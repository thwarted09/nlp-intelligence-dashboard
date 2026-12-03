"""
MongoDB Schema Discovery, Nested Field Extraction & Safe BSON Serialization
===========================================================================
Makes the NLP dashboard database-independent by:
1. Sampling documents to discover top-level AND nested (dot-notation) fields.
2. Automatically ranking/detecting the best text field (e.g. `raw_payload.summary`,
   `text`, `content`, `body`, `description`, etc.) without hardcoding schemas.
3. Extracting text from arbitrary nested paths (`a.b.c`) and serializing any BSON types.
"""

from __future__ import annotations
from typing import Any, Dict, List, Optional, Tuple
from bson import ObjectId

PREFERRED_TEXT_LEAVES = [
    "text",
    "content",
    "body",
    "summary",
    "article",
    "description",
    "message",
    "tweet",
    "abstract",
    "transcript",
    "interception_detail",
    "combat_test_record",
    "title",
]

IGNORED_TEXT_LEAVES = {
    "_id", "id", "url", "link", "domain", "lang", "language",
    "source_name", "source", "timestamp", "createdat", "published_date",
    "date", "username", "country", "country_iso",
}


def serialize_bson(value: Any) -> Any:
    """Recursively convert BSON types (ObjectId, datetime, bytes) to JSON-safe values."""
    if isinstance(value, ObjectId):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, dict):
        return {str(k): serialize_bson(v) for k, v in value.items()}
    if isinstance(value, list):
        return [serialize_bson(v) for v in value]
    return value


def get_nested_value(doc: Dict[str, Any], dot_path: str) -> Any:
    """Retrieve a value from a nested dict using dot-notation (e.g. 'raw_payload.summary')."""
    if not dot_path or not isinstance(doc, dict):
        return None
    if dot_path in doc:
        return doc[dot_path]
    curr: Any = doc
    for part in dot_path.split("."):
        if isinstance(curr, dict) and part in curr:
            curr = curr[part]
        else:
            return None
    return curr


def _collect_string_paths(
    obj: Any,
    prefix: str = "",
    depth: int = 0,
    max_depth: int = 3,
    out: Optional[List[Tuple[str, str]]] = None,
) -> List[Tuple[str, str]]:
    if out is None:
        out = []
    if depth > max_depth or not isinstance(obj, dict):
        return out
    for k, v in obj.items():
        if k == "_id":
            continue
        path = f"{prefix}.{k}" if prefix else k
        if isinstance(v, str) and v.strip():
            out.append((path, v.strip()))
        elif isinstance(v, dict):
            _collect_string_paths(v, path, depth + 1, max_depth, out)
    return out


def _collect_all_paths(
    obj: Any,
    prefix: str = "",
    depth: int = 0,
    max_depth: int = 3,
    seen: Optional[List[str]] = None,
) -> List[str]:
    if seen is None:
        seen = []
    if depth > max_depth or not isinstance(obj, dict):
        return seen
    for k, v in obj.items():
        path = f"{prefix}.{k}" if prefix else k
        if path not in seen:
            seen.append(path)
        if isinstance(v, dict):
            _collect_all_paths(v, path, depth + 1, max_depth, seen)
    return seen


def _is_url_like(val: str) -> bool:
    low = val.lower().strip()
    return low.startswith("http://") or low.startswith("https://")


def discover_collection_schema(coll, sample_limit: int = 15) -> Dict[str, Any]:
    """
    Sample up to `sample_limit` documents from a MongoDB collection to discover
    all top-level and nested dot-notation fields and rank candidate text fields.
    """
    sample_docs = list(coll.find({}).limit(sample_limit))
    if not sample_docs:
        return {
            "fields": [],
            "textCandidates": [],
            "detectedTextField": "text",
        }

    all_fields: List[str] = []
    field_lengths: Dict[str, List[int]] = {}
    url_counts: Dict[str, int] = {}

    for doc in sample_docs:
        for p in _collect_all_paths(doc):
            if p not in all_fields:
                all_fields.append(p)
        for path, val in _collect_string_paths(doc):
            field_lengths.setdefault(path, []).append(len(val))
            if _is_url_like(val):
                url_counts[path] = url_counts.get(path, 0) + 1

    scored_candidates: List[Tuple[float, str, float]] = []
    for path, lengths in field_lengths.items():
        leaf = path.split(".")[-1].lower()
        avg_len = sum(lengths) / len(lengths)
        url_ratio = url_counts.get(path, 0) / len(lengths)

        if url_ratio > 0.5 or leaf in {"_id", "id", "url", "link", "country_iso", "lang", "language"}:
            continue

        score = avg_len
        if leaf in PREFERRED_TEXT_LEAVES:
            priority_bonus = (len(PREFERRED_TEXT_LEAVES) - PREFERRED_TEXT_LEAVES.index(leaf)) * 40.0
            score += priority_bonus
        if leaf in IGNORED_TEXT_LEAVES:
            score *= 0.2

        scored_candidates.append((score, path, avg_len))

    scored_candidates.sort(key=lambda x: x[0], reverse=True)
    text_candidates = [
        {"path": path, "avgLength": round(avg_len, 1)}
        for _, path, avg_len in scored_candidates
    ]
    detected = scored_candidates[0][1] if scored_candidates else (all_fields[0] if all_fields else "text")

    return {
        "fields": all_fields[:30],
        "textCandidates": text_candidates[:15],
        "detectedTextField": detected,
    }


def extract_text_from_doc(
    doc: Dict[str, Any],
    requested_field: Optional[str] = None,
    detected_field: Optional[str] = None,
) -> str:
    """
    Extract the primary NLP text from an arbitrary MongoDB document.
    Supports dot-notation paths and nested payloads (e.g. `raw_payload.summary`).
    """
    if requested_field and requested_field != "auto":
        val = get_nested_value(doc, requested_field)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, list):
            joined = " ".join(str(x) for x in val if isinstance(x, str) and x.strip())
            if joined:
                return joined

    if detected_field:
        val = get_nested_value(doc, detected_field)
        if isinstance(val, str) and val.strip() and not _is_url_like(val):
            return val.strip()

    string_paths = _collect_string_paths(doc)
    for leaf_target in PREFERRED_TEXT_LEAVES:
        for path, val in string_paths:
            if path.split(".")[-1].lower() == leaf_target and not _is_url_like(val):
                return val

    meaningful_parts = []
    for path, val in string_paths:
        leaf = path.split(".")[-1].lower()
        if leaf in IGNORED_TEXT_LEAVES or _is_url_like(val):
            continue
        if len(val) > 3:
            meaningful_parts.append(val)

    if meaningful_parts:
        return ". ".join(meaningful_parts[:8])

    return " ".join(val for _, val in string_paths[:5])
