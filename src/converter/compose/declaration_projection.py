"""Projection bindings for generated declarations.

A single Ren'Py image name can resolve to different layer stacks under
different store states.  The probe records the exact store values it used for
each proof; this module turns those values into a strict binding that the
generated proxy can check at runtime.  A binding is only accepted when it is
non-empty and mutually exclusive with every other binding for the same image
name.  Anything else stays unresolved.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import cast

from ..utility.immutability import JsonValue

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _supported_value(value: JsonValue) -> bool:
    if value is None or isinstance(value, (bool, int, str)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def is_valid_projection(value: object) -> bool:
    """Return whether *value* is a usable store projection binding."""

    if not isinstance(value, Mapping) or not value:
        return False
    for key, item in value.items():
        if not isinstance(key, str) or not _IDENTIFIER_RE.fullmatch(key):
            return False
        if not _supported_value(item):  # type: ignore[arg-type]
            return False
    return True


def common_projection(
    projections: Sequence[Mapping[str, JsonValue]],
) -> dict[str, JsonValue]:
    """Return the projection entries every proof agrees on."""

    usable = [
        {key: item for key, item in projection.items() if _supported_value(item)}
        for projection in projections
        if is_valid_projection(projection)
    ]
    if not usable:
        return {}
    result = dict(usable[0])
    for other in usable[1:]:
        for key in tuple(result):
            if key not in other or other[key] != result[key]:
                del result[key]
    return {key: result[key] for key in sorted(result)}


def projections_disjoint(
    left: object,
    right: object,
) -> bool:
    """Return whether at least one shared store value distinguishes two proofs.

    Comparison follows Python/Ren'Py equality, so ``1``, ``1.0``, and ``True``
    are treated as the same runtime state instead of a false discriminator.
    """

    if not is_valid_projection(left) or not is_valid_projection(right):
        return False
    left_map = cast(Mapping[str, JsonValue], left)
    right_map = cast(Mapping[str, JsonValue], right)
    return any(
        left_map[key] != right_map[key]
        for key in set(left_map).intersection(right_map)
    )


def bindings_are_mutually_exclusive(
    projections: Sequence[object],
) -> bool:
    """Return whether every pair of bindings has an exact discriminator."""

    if len(projections) < 2:
        return False
    for index, left in enumerate(projections):
        if not is_valid_projection(left):
            return False
        for right in projections[index + 1 :]:
            if not projections_disjoint(left, right):
                return False
    return True


__all__ = [
    "bindings_are_mutually_exclusive",
    "common_projection",
    "is_valid_projection",
    "projections_disjoint",
]
