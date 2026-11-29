"""Helpers for deeply immutable JSON-shaped payloads.

JSON objects and arrays are mutable in their ordinary Python forms.  Host
boundaries that retain parsed values use the helpers in this module to copy
those values into recursively immutable containers.  Explicit thaw helpers
create detached ordinary containers only when a caller needs a working copy or
a JSON serialization payload.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | tuple["JsonValue", ...] | Mapping[str, "JsonValue"]


def freeze_json(value: object) -> JsonValue:
    """Return a recursively immutable copy of one JSON-shaped value.

    Objects are copied before they are wrapped so later mutations of the
    caller's dictionaries or lists cannot leak into the immutable payload.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return freeze_mapping(value)
    if isinstance(value, (list, tuple)):
        return tuple(freeze_json(item) for item in value)
    raise TypeError(
        "JSON payloads must contain only scalar, list, and object values; "
        f"got {type(value).__name__}"
    )


def freeze_mapping(value: Mapping[str, object]) -> Mapping[str, JsonValue]:
    """Return a recursively immutable copy of one string-keyed mapping."""
    frozen: dict[str, JsonValue] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise TypeError("JSON mapping keys must be strings")
        frozen[key] = freeze_json(item)
    return MappingProxyType(frozen)


def thaw_json(value: object) -> object:
    """Return a detached mutable JSON-shaped copy of an immutable payload."""
    if isinstance(value, Mapping):
        return {key: thaw_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [thaw_json(item) for item in value]
    return value


__all__ = [
    "JsonScalar",
    "JsonValue",
    "freeze_json",
    "freeze_mapping",
    "thaw_json",
]
