"""Extraction of selected string values from MongoDB document paths."""

from collections.abc import Mapping
from typing import Any


def extract_text_field(document: Mapping[str, Any], field_path: str) -> str:
    """Extract strings at a dot path; array strings retain traversal order."""
    if not field_path:
        return ""

    path_segments = field_path.split(".")
    if any(not segment for segment in path_segments):
        return ""

    pending = [(document, 0)]
    text_values = []

    while pending:
        value, path_index = pending.pop()

        if path_index == len(path_segments):
            if isinstance(value, str):
                if value.strip():
                    text_values.append(value.strip())
            elif isinstance(value, (list, tuple)):
                pending.extend((item, path_index) for item in reversed(value))
            continue

        if isinstance(value, Mapping):
            segment = path_segments[path_index]
            if segment in value:
                pending.append((value[segment], path_index + 1))
        elif isinstance(value, (list, tuple)):
            pending.extend((item, path_index) for item in reversed(value))

    return "\n".join(text_values)
