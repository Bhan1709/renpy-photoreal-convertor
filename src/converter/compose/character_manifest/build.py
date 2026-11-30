"""Derive the downstream character manifest from an authoritative runtime manifest."""

from __future__ import annotations

from collections.abc import Iterable

from ...utility.immutability import JsonValue
from ..runtime_manifest.schema import RuntimeManifest, canonical_hash
from .schema import CharacterAssociationRecord, CharacterManifest


def _sorted_unique(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted({value for value in values if value}))


def _image_tag(image_name: str) -> str:
    return image_name.strip().split(" ", 1)[0].casefold()


def build_character_manifest(manifest: RuntimeManifest) -> CharacterManifest:
    """Project one validated runtime manifest into a character manifest."""

    characters = manifest.characters
    character_ids = {character.character_id for character in characters}
    tag_owners: dict[str, set[str]] = {}
    for character in characters:
        for tag in character.image_tags:
            tag_owners.setdefault(tag.casefold(), set()).add(character.character_id)
    tags_by_character = {
        character.character_id: {
            tag.casefold()
            for tag in character.image_tags
            if len(tag_owners.get(tag.casefold(), ())) == 1
        }
        for character in characters
    }

    image_names: dict[str, set[str]] = {item: set() for item in character_ids}
    source_paths: dict[str, set[str]] = {item: set() for item in character_ids}
    recipe_ids: dict[str, set[str]] = {item: set() for item in character_ids}
    declaration_names: dict[str, set[str]] = {item: set() for item in character_ids}
    output_images: dict[str, set[str]] = {item: set() for item in character_ids}
    provenance: dict[str, set[str]] = {item: set() for item in character_ids}
    usage_counts: dict[str, int] = {item: 0 for item in character_ids}
    for character in characters:
        provenance[character.character_id].add(character.provenance)

    for image in manifest.images:
        tag = _image_tag(image.name)
        attributes = {attribute.casefold() for attribute in image.attributes}
        for character in characters:
            tags = tags_by_character[character.character_id]
            if tag not in tags and not (tags & attributes):
                continue
            character_id = character.character_id
            image_names[character_id].add(image.name)
            source_paths[character_id].update(image.asset_paths)
            provenance[character_id].add("runtime:image_tag")

    for usage in manifest.usages:
        for character_id in usage.character_ids:
            if character_id not in character_ids:
                continue
            usage_counts[character_id] += 1
            if usage.image_name:
                image_names[character_id].add(usage.image_name)
            provenance[character_id].add("runtime:usage")

    for recipe in manifest.recipes:
        raw_output = recipe.guards.get("output_image")
        output_image = raw_output if isinstance(raw_output, str) else ""
        for character_id in recipe.character_ids:
            if character_id not in character_ids:
                continue
            recipe_ids[character_id].add(recipe.recipe_id)
            if recipe.declaration_name:
                declaration_names[character_id].add(recipe.declaration_name)
            if output_image:
                output_images[character_id].add(output_image)
            source_paths[character_id].update(layer.path for layer in recipe.layers)
            source_paths[character_id].update(recipe.source_hashes)
            provenance[character_id].add("runtime:recipe")

    for rewrite in manifest.rewrites:
        for character_id in rewrite.character_ids:
            if character_id not in character_ids:
                continue
            if rewrite.declaration_name:
                declaration_names[character_id].add(rewrite.declaration_name)
            provenance[character_id].add("runtime:rewrite")

    associations = tuple(
        CharacterAssociationRecord(
            character_id=character.character_id,
            slug=character.slug,
            image_tags=_sorted_unique(tags_by_character[character.character_id]),
            image_names=_sorted_unique(image_names[character.character_id]),
            source_paths=_sorted_unique(source_paths[character.character_id]),
            recipe_ids=_sorted_unique(recipe_ids[character.character_id]),
            declaration_names=_sorted_unique(declaration_names[character.character_id]),
            output_images=_sorted_unique(output_images[character.character_id]),
            usage_count=usage_counts[character.character_id],
            say_count=character.say_count,
            say_with_image_count=character.say_with_image_count,
            provenance="|".join(sorted(provenance[character.character_id])),
            diagnostics=tuple(character.diagnostics),
        )
        for character in characters
    )

    relevant_terms = ("character", "speaker", "alias", "ambiguous")
    diagnostics = _sorted_unique(
        item
        for item in manifest.diagnostics
        if any(term in item.casefold() for term in relevant_terms)
    )
    for association in associations:
        diagnostics += tuple(
            item for item in association.diagnostics if item not in diagnostics
        )

    counts: dict[str, JsonValue] = {
        "characters": len(manifest.characters),
        "character_aliases": len(manifest.character_aliases),
        "speaker_observations": len(manifest.speaker_observations),
        "associations": len(associations),
        "matched_speaker_observations": sum(
            1
            for observation in manifest.speaker_observations
            if observation.matched_character_id is not None
        ),
        "associated_characters": sum(
            1
            for association in associations
            if association.image_names
            or association.recipe_ids
            or association.output_images
        ),
    }

    return CharacterManifest(
        runtime=manifest.runtime,
        game=manifest.game,
        source_manifest_sha256=canonical_hash(manifest.to_dict()),
        characters=manifest.characters,
        character_aliases=manifest.character_aliases,
        speaker_observations=manifest.speaker_observations,
        associations=associations,
        diagnostics=diagnostics,
        stats={"counts": counts},
    )


__all__ = ["build_character_manifest"]
