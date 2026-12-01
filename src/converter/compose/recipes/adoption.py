"""Registry keys that publish file-path composites to Ren'Py's image registry.

A ``show expression "path"`` statement never consults ``renpy.store.images``:
Ren'Py's ``easy.displayable`` turns a quoted path containing a dot straight
into ``renpy.store.Image(path)``, which loads the file and bypasses the
registry entirely.  To let the generated declaration's proxy intercept such a
statement, the operand has to be rewritten to a registered image key.

Ren'Py derives a sprite's tag from the *first* token of an image name
(``renpy/exports/displayexports.py``: ``key = tag or name[0]``).  A file path
such as ``xxx/alien/alien3Eye.png`` would therefore become the tag ``xxx``,
and every other ``xxx/...`` overlay would collide with it: Ren'Py keeps one
sprite per tag, so the second ``show`` would silently replace the first and
the overlays would stop stacking.

File-path composites therefore publish under a synthetic key whose first token
is unique per asset.  The ``compose_`` prefix keeps the key out of the game's
own tag namespace, the mangled path keeps the generated declaration readable,
and a short digest of the path guarantees that two assets can never share a
key.  The digest makes the key a function of the path alone, so the recipe
builder and the script patch always derive the same key.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Container, Iterable, Mapping

_ADOPTION_PREFIX = "compose"
_UNSAFE_RE = re.compile(r"[^A-Za-z0-9]+")


def _normalized(image_name: str) -> str:
    """Return the canonical spelling of one asset path."""

    return image_name.replace("\\", "/").strip("/")


def _mangled(image_name: str) -> str:
    """Return the readable part of an adoption key for one asset path."""

    body = _UNSAFE_RE.sub("_", _normalized(image_name)).strip("_")
    if not body:
        raise ValueError(f"expression source has no usable name: {image_name!r}")
    if not body[0].isalpha() and body[0] != "_":
        body = f"_{body}"
    return body


def _digest(image_name: str) -> str:
    """Return the collision-proof suffix for one asset path."""

    return hashlib.sha256(_normalized(image_name).encode("utf-8")).hexdigest()[:8]


def adoption_key_for(image_name: str) -> str:
    """Return the registry key that publishes one file-path composite.

    The key is a single Ren'Py identifier, so the sprite tag is unique per
    asset and independent overlays keep stacking.
    """

    return f"{_ADOPTION_PREFIX}_{_mangled(image_name)}_{_digest(image_name)}"


def adoption_keys_for(image_names: Iterable[str]) -> Mapping[str, str]:
    """Return the adoption key of every name in *image_names*.

    Only names that address an asset file belong here: a registered Ren'Py
    image keeps its original declaration name.
    """

    return {name: adoption_key_for(name) for name in sorted(set(image_names))}


def image_name_tokens(name: str) -> tuple[str, ...]:
    """Return the image-name tokens of one image name or asset path.

    ``xxx/alien/alien3Eye.png`` becomes ``("xxx", "alien", "alien3Eye", "png")``,
    the key a ``show xxx alien alien3Eye png`` statement looks up in Ren'Py's
    image registry.
    """

    return tuple(
        token
        for token in re.split(r"[/\s]+", name.replace("\\", "/"))
        if token
    )


def registry_key_for(
    declaration_name: str,
    image_name: str,
    registered: Container[str],
) -> tuple[str, ...]:
    """Return the registry key that publishes one composite.

    A composite whose source is an asset file was never a registered Ren'Py
    image: the original ``show expression "path"`` statement loaded the file
    directly.  Such a composite publishes under its synthetic adoption key so
    the statement can be rewritten to a key the registry actually knows.

    A composite of a registered image keeps the declaration name the recipe
    builder derived from that image and its attributes.
    """

    if image_name and image_name not in registered:
        return (adoption_key_for(image_name),)
    return image_name_tokens(declaration_name)


__all__ = [
    "adoption_key_for",
    "adoption_keys_for",
    "image_name_tokens",
    "registry_key_for",
]
