"""Tolerant readers for analysis and diff payloads.

Payloads are JSON-shaped mappings that may come from a stored ``analysis.json``, so every reader
accepts any value and falls back to an empty result instead of raising.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence


def as_mapping(value: object) -> Mapping[str, object]:
    """Return ``value`` when it is a mapping, else an empty mapping."""

    return value if isinstance(value, Mapping) else {}


def as_items(value: object) -> list[Mapping[str, object]]:
    """Return the mappings in a sequence (not a string or bytes), else an empty list."""

    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def as_int(value: object) -> int:
    """Return ``value`` when it is an integer (not a boolean), else 0."""

    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value
