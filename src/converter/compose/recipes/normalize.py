"""Canonical recipe identity and generated declaration naming."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath

from ..errors import ResolutionError
from ..render.guards import normalize_source_path
from ..runtime_manifest.schema import (
    RecipeLayer,
    Renderer,
    canonical_hash,
)

_RECIPE_IDENTITY_VERSION = 1
_COMPOSITE_ID_RE = re.compile(r"composite[\s_-]*id", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DECLARATION_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ]*$")


def normalize_layers(layers: Iterable[RecipeLayer]) -> tuple[RecipeLayer, ...]:
    """Return layers with portable paths and canonical numeric values."""

    result: list[RecipeLayer] = []
    for layer in layers:
        try:
            path = normalize_source_path(layer.path, field_name="recipe layer path")
        except ValueError as exc:
            raise ResolutionError(f"unsafe recipe layer path {layer.path!r}: {exc}") from exc
        x_pos = 0.0 if layer.pos[0] == 0 else float(layer.pos[0])
        y_pos = 0.0 if layer.pos[1] == 0 else float(layer.pos[1])
        result.append(
            RecipeLayer(
                path=path,
                pos=(x_pos, y_pos),
                crop=layer.crop,
                alpha=float(layer.alpha),
                zoom=float(layer.zoom),
                matrixcolor=layer.matrixcolor,
                blend=layer.blend,
                image_id=layer.image_id,
                layer_id=layer.layer_id,
            )
        )
    return tuple(result)


def recipe_id_for(
    layers: Iterable[RecipeLayer],
    size: tuple[int, int],
    renderer: Renderer,
    proofs: Iterable[str],
    usage_ids: Iterable[str],
) -> str:
    """Return the content-derived identity of one final source stack.

    Proof and usage identifiers are validated for determinism but deliberately
    excluded from the hash: recipes dedupe by visual source-stack identity, not
    by statement or proof provenance.
    """

    normalized = normalize_layers(layers)
    proof_ids = tuple(sorted({str(item) for item in proofs}))
    usages = tuple(sorted({str(item) for item in usage_ids}))
    if not proof_ids and not usages:
        raise ResolutionError("recipe identity requires a proof or usage ID")
    if size[0] <= 0 or size[1] <= 0:
        raise ResolutionError("recipe identity requires a positive size")
    payload = {
        "version": _RECIPE_IDENTITY_VERSION,
        "renderer": renderer,
        "size": [size[0], size[1]],
        "layers": [layer.to_dict() for layer in normalized],
    }
    return canonical_hash(payload)


def declaration_name_for(
    image_name: str,
    attributes: Iterable[str],
    recipe_id: str,
) -> str:
    """Return the original image name this generated declaration overrides.

    Runtime image identities use ``/`` as the token separator.  Ren'Py image
    declarations use spaces for the same tokens, so the manifest name is
    translated back to declaration syntax.  Underscores are part of a Ren'Py
    identifier and stay inside one token.  Attributes are appended verbatim;
    the optional recipe ID only binds the call to one content-addressed recipe.
    """

    if not recipe_id:
        raise ResolutionError("declaration name requires a recipe ID")
    raw_tokens = str(image_name).replace("\\", "/").split("/")
    raw_tokens.extend(str(item) for item in attributes)
    tokens: list[str] = []
    for raw in raw_tokens:
        if _COMPOSITE_ID_RE.search(raw):
            raise ResolutionError("generated declaration name contains composite_id")
        tokens.extend(_TOKEN_RE.findall(raw.replace("/", " ")))
    if not tokens:
        raise ResolutionError("generated declaration name has no valid tokens")
    candidate = re.sub(r"\s+", " ", " ".join(tokens)).strip()
    if not _DECLARATION_NAME_RE.fullmatch(candidate):
        raise ResolutionError(f"invalid generated declaration name: {candidate!r}")
    if _COMPOSITE_ID_RE.search(candidate):
        raise ResolutionError("generated declaration name contains composite_id")
    return candidate


def _fallback_source_folder(image_name: str) -> str:
    """Return a readable folder when source paths have no common parent."""

    tokens = _TOKEN_RE.findall(str(image_name).replace("/", " "))
    if tokens:
        try:
            return normalize_source_path(tokens[0], field_name="source folder")
        except ValueError:
            pass
    return "_mixed"


def source_folder_for(
    source_paths: Iterable[str], image_name: str = ""
) -> str:
    """Return the common parent folder of one recipe's source assets.

    Layer paths are normalized before comparison, so mixed separators and
    ``game/`` prefixes cannot create duplicate or unsafe folders.  Recipes that
    draw from unrelated folders fall back to the first image-name token, then
    to ``_mixed``.
    """

    parents: list[tuple[str, ...]] = []
    for raw in source_paths:
        try:
            normalized = normalize_source_path(str(raw), field_name="source folder")
        except ValueError:
            continue
        parts = PurePosixPath(normalized).parent.parts
        if not parts:
            return _fallback_source_folder(image_name)
        parents.append(parts)

    if not parents:
        return _fallback_source_folder(image_name)

    common: list[str] = []
    for index in range(min(len(parts) for parts in parents)):
        token = parents[0][index]
        if not all(parts[index] == token for parts in parents[1:]):
            break
        common.append(token)
    if not common:
        return _fallback_source_folder(image_name)

    return normalize_source_path("/".join(common), field_name="source folder")


def _character_folder(
    character_ids: Sequence[str],
    character_slugs: Mapping[str, str],
) -> str | None:
    """Return a character folder only for one unambiguous known character."""

    unique = tuple(dict.fromkeys(str(item) for item in character_ids))
    if len(unique) != 1:
        return None
    slug = character_slugs.get(unique[0])
    if not slug:
        return None
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug):
        return None
    return "characters/" + slug


def generated_image_relative(
    recipe_id: str,
    output_dir: str | Path,
    game_root: str | Path,
    *,
    suffix: str = ".png",
    source_paths: Iterable[str] = (),
    image_name: str = "",
    character_ids: Sequence[str] = (),
    character_slugs: Mapping[str, str] | None = None,
) -> str:
    """Return the safe manifest-relative path of a generated raster.

    A recipe tied to exactly one known character is grouped under
    ``recipes/characters/<slug>/``.  Unassociated, multi-character, and
    ambiguous stacks keep the source-folder layout so no composite is filed
    under a character the runtime did not uniquely prove.
    """

    root = Path(game_root).resolve()
    output = Path(output_dir).resolve()
    try:
        relative = output.relative_to(root)
    except ValueError:
        relative = Path("composites")
    if relative == Path("."):
        relative = Path("composites")
    normalized_suffix = suffix if suffix.startswith(".") else "." + suffix
    folder = _character_folder(
        character_ids,
        {} if character_slugs is None else character_slugs,
    )
    if folder is None:
        folder = source_folder_for(source_paths, image_name)
    candidate = relative / "recipes" / folder / f"{recipe_id}{normalized_suffix}"
    return normalize_source_path(candidate.as_posix(), field_name="generated image")


__all__ = [
    "declaration_name_for",
    "generated_image_relative",
    "normalize_layers",
    "recipe_id_for",
    "source_folder_for",
]
