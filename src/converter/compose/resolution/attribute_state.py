"""Host reimplementation of Ren'Py layered-image attribute bookkeeping."""

from __future__ import annotations

from collections.abc import Iterable

from ..runtime_manifest.schema import ImageDefinition


def compute_banned(image: ImageDefinition, attributes: Iterable[str]) -> frozenset[str]:
    """Return the attributes incompatible with *attributes* for one image.

    Ren'Py bans every attribute that shares a group with a supplied attribute.
    The supplied attributes themselves remain usable so an explicitly shown
    attribute can still select its layer.
    """

    supplied = frozenset(attributes)
    banned: set[str] = set()
    for attribute in supplied:
        for group in image.attribute_to_groups.get(attribute, ()):
            banned.update(image.group_to_attributes.get(group, ()))
    banned.difference_update(supplied)
    return frozenset(banned)


def inject_defaults(image: ImageDefinition, attributes: Iterable[str]) -> frozenset[str]:
    """Return attributes after adding non-banned Ren'Py group defaults."""

    result = set(attributes)
    for layer in image.layers:
        candidates: list[str] = []
        if layer.default and layer.attribute is not None:
            candidates.append(layer.attribute)
        candidates.extend(layer.defaults)
        for attribute in candidates:
            if attribute in result:
                continue
            if attribute in compute_banned(image, result):
                continue
            result.add(attribute)
    return frozenset(result)


__all__ = ["compute_banned", "inject_defaults"]
