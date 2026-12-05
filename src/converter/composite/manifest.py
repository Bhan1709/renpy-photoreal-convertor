"""Manifest builders for characters and composites."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from .models import CharacterDef, CompositeRecord, CompositeUsage, ImageDef


def _norm_tag(name: str) -> str:
    # Ren'Py show statements use tag + attributes; tag is first token.
    return name.strip().split()[0]


def build_character_manifest(characters: list[CharacterDef], images: list[ImageDef], usages: list[CompositeUsage]) -> dict[str, Any]:
    # Merge by image_tag when present, else by display_name, else by variable.
    merged: dict[str, CharacterDef] = {}
    for c in characters:
        key = f"tag:{c.image_tag}" if c.image_tag else f"name:{c.display_name.lower().strip()}"
        if key not in merged:
            c.aliases.add(c.display_name)
            c.speaker_variables.add(c.variable)
            merged[key] = c
            continue
        m = merged[key]
        m.aliases.add(c.display_name)
        m.aliases.update(c.aliases)
        m.speaker_variables.add(c.variable)
        m.speaker_variables.update(c.speaker_variables)
        if not m.image_tag and c.image_tag:
            m.image_tag = c.image_tag
        refs = m.metadata.setdefault("source_refs", [])
        if isinstance(refs, list):
            refs.append({"variable": c.variable, "source_file": c.source_file, "line": c.line})

    # aliases from speaker usage
    speaker_counts: dict[str, int] = defaultdict(int)
    for u in usages:
        if u.statement == "dialogue" and u.speaker:
            speaker_counts[u.speaker] += 1

    tag_to_images: dict[str, list[str]] = defaultdict(list)
    for img in images:
        tag_to_images[_norm_tag(img.name)].append(img.name)

    records = []
    for key, c in sorted(merged.items(), key=lambda kv: (kv[1].display_name.lower(), kv[0])):
        image_tag = c.image_tag
        comps = sorted(set(tag_to_images.get(image_tag, []))) if image_tag else []
        dialogue_count = sum(speaker_counts.get(v, 0) for v in c.speaker_variables)
        records.append(
            {
                "key": key,
                "variable": c.variable,
                "display_name": c.display_name,
                "image_tag": image_tag,
                "aliases": sorted(set(c.aliases)),
                "speaker_variables": sorted(set(c.speaker_variables)),
                "dialogue_count": dialogue_count,
                "composites": comps,
                "side_images": sorted([n for n in comps if n.lower().startswith("side ")]),
                "source_file": c.source_file,
                "line": c.line,
                "metadata": {k: (sorted(v) if isinstance(v, set) else v) for k, v in c.metadata.items()},
            }
        )
    return {"schema": 1, "characters": records}


def build_composite_manifest(records: list[CompositeRecord]) -> dict[str, Any]:
    return {
        "schema": 1,
        "composites": [
            {
                "name": r.name,
                "kind": r.kind,
                "output_path": r.output_path,
                "source_file": r.source_file,
                "line": r.line,
                "components": r.components,
                "usages": r.usages,
                "character": r.character,
                "status": r.status,
                "error": r.error,
                "metadata": r.metadata,
            }
            for r in records
        ],
    }


def build_usage_index(usages: list[CompositeUsage]) -> dict[str, list[dict[str, Any]]]:
    idx: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for u in usages:
        if u.statement == "dialogue":
            continue
        tag = _norm_tag(u.composite_name)
        idx[tag].append(
            {
                "source_file": u.source_file,
                "line": u.line,
                "statement": u.statement,
                "name": u.composite_name,
                "context": u.context,
            }
        )
    return idx


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
