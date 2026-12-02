"""Merge the runtime introspection shard into render plans and manifests.

Pure, testable host-side logic: consumes the NDJSON shard produced by
:mod:`converter.composite.runtime_export` and produces

- per-image state plans as :class:`RuntimeState` with ``ComponentRef``
  components. Layered images arrive with worker-resolved **full stacks** (one
  state per observed attribute set, condition branches evaluated against the
  store); states are deduplicated by their full ordered-stack fingerprint.
  Defs without worker states fall back to host-side partitioning.
- script-usage mapping (every show/scene/hide site per image),
- scene association (scene anchors, shown tags, speakers),
- character records with dialogue counts and composite links.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import ComponentRef

RENDERABLE_KINDS = ("file", "image")
_COMPONENT_KINDS = ("file", "image", "displayable", "expression", "color", "unknown")


@dataclass
class RuntimeState:
    """One renderable state of a composite (a file on disk once rendered)."""

    suffix: str
    components: list[ComponentRef]
    state: dict[str, Any] = field(default_factory=dict)


@dataclass
class RuntimeComposite:
    """A runtime-resolved image and everything needed to render/manifest it."""

    name: str
    tag: str
    kind: str
    character: str | None
    states: list[RuntimeState]
    usages: list[dict[str, Any]]
    components: list[dict[str, Any]]
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ShardData:
    meta: dict[str, Any]
    image_defs: list[dict[str, Any]]
    usages: list[dict[str, Any]]
    characters: list[dict[str, Any]]


def _safe(text: str, maxlen: int) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in text)
    # Collapse underscore runs (e.g. from " == ") for readable filenames.
    while "__" in cleaned:
        cleaned = cleaned.replace("__", "_")
    return cleaned.strip("_")[:maxlen].strip("_")


def load_shard(path: Path) -> ShardData:
    """Load an introspection NDJSON shard written by the worker."""
    meta: dict[str, Any] = {}
    image_defs: list[dict[str, Any]] = []
    usages: list[dict[str, Any]] = []
    characters: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            rtype = rec.get("type")
            if rtype == "meta":
                meta = rec
            elif rtype == "image_def":
                image_defs.append(rec)
            elif rtype == "usage":
                usages.append(rec)
            elif rtype == "character":
                characters.append(rec)
    return ShardData(meta=meta, image_defs=image_defs, usages=usages, characters=characters)


def to_component_ref(comp: dict[str, Any]) -> ComponentRef:
    """Convert a shard component dict into a renderer ``ComponentRef``."""
    kind = comp.get("kind", "unknown")
    if kind not in _COMPONENT_KINDS:
        # e.g. "dynamic" placeholders emitted for unevaluated displayables
        kind = "displayable"
    crop = comp.get("crop")
    crop_tuple: tuple[int, int, int, int] | None = None
    if isinstance(crop, (list, tuple)) and len(crop) == 4:
        crop_tuple = tuple(int(v) if v is not None and int(v) >= 0 else 0 for v in crop)  # type: ignore[assignment]
    alpha = comp.get("alpha")
    zoom = comp.get("zoom")
    return ComponentRef(
        source=str(comp.get("source", "")),
        kind=kind,
        layer=comp.get("layer"),
        group=comp.get("group"),
        attribute=comp.get("attribute"),
        condition=comp.get("condition"),
        transform=comp.get("transform"),
        x=int(comp.get("x", 0) or 0),
        y=int(comp.get("y", 0) or 0),
        zorder=int(comp.get("zorder", 0) or 0),
        flip_x=bool(comp.get("flip_x")),
        flip_y=bool(comp.get("flip_y")),
        alpha=float(alpha) if alpha is not None else None,
        zoom=float(zoom) if zoom is not None else None,
        crop=crop_tuple,
    )


def _fingerprint(components: list[ComponentRef]) -> str:
    """Hash the full ordered stack (user point 4): never just the changed attr."""
    key = tuple(
        sorted(
            (c.source, c.x, c.y, c.zorder, c.flip_x, c.flip_y, c.alpha, c.zoom, c.crop)
            for c in components
        )
    )
    return hashlib.sha1(repr(key).encode("utf-8")).hexdigest()[:12]


def plan_states(image_def: dict[str, Any]) -> list[RuntimeState]:
    """Plan the renderable states for one shard ``image_def``.

    - layered images with worker-resolved ``states``: use them directly — each
      is a COMPLETE layer stack (defaults + attribute selection + every
      condition branch evaluated against the store). Deduplicate by full-stack
      fingerprint and name variants after their attribute sets.
    - ``conditionswitch``: one state per condition branch (branch order
      preserved, components grouped by their condition string).
    - everything else (host fallback): condition-gated components are
      partitioned into a base state plus one variant per distinct condition —
      never stacked into one image.
    - ``displayable`` (ATL images): animation frames are collapsed to one
      component per (x, y, zorder) position — first frame wins.
    """
    kind = image_def.get("kind", "displayable")

    worker_states = image_def.get("states")
    if worker_states:
        states: list[RuntimeState] = []
        seen_fp: dict[str, str] = {}
        used_suffixes: set[str] = set()
        for st in worker_states:
            comps = [to_component_ref(c) for c in st.get("components", [])]
            comps = [c for c in comps if c.kind in RENDERABLE_KINDS]
            if not comps:
                continue
            fp = _fingerprint(comps)
            if fp in seen_fp:
                # Identical full stack from a different attribute set.
                continue
            attrs = st.get("attrs", [])
            state_tag = st.get("state_tag")
            if attrs:
                safe = "_".join(_safe(a, 24) for a in attrs)[:80] or "variant"
                suffix = f"__{safe}"
            elif state_tag:
                suffix = f"__{_safe(str(state_tag), 80)}"
            else:
                suffix = ""
            n = 2
            while suffix in used_suffixes:
                suffix = f"{suffix}_{n}"
                n += 1
            used_suffixes.add(suffix)
            seen_fp[fp] = suffix
            # P0.5: preserve WHY this state exists — coverage, the variable
            # combo that produced it, its state tag, and the worker's full
            # state record (truncation budgets included).
            worker_state_meta = {
                "kind": kind,
                "coverage": st.get("coverage", "runtime-resolved"),
                "attrs": attrs,
                "fingerprint": fp,
                "assumptions": int(st.get("assumptions", 0) or 0),
                "component_count": len(comps),
            }
            for extra_key in ("symbolic_overrides", "state_tag", "missing_groups",
                              "missing_always_count"):
                if st.get(extra_key):
                    worker_state_meta[extra_key] = st[extra_key]
            states.append(RuntimeState(suffix=suffix, components=comps, state=worker_state_meta))
        if states:
            return states

    comps = [to_component_ref(c) for c in image_def.get("components", [])]
    fileish = [c for c in comps if c.kind in RENDERABLE_KINDS]
    if not fileish:
        return []

    if kind == "conditionswitch":
        groups: dict[str, list[ComponentRef]] = {}
        order: list[str] = []
        for c in comps:
            cond = c.condition or ""
            if cond not in groups:
                groups[cond] = []
                order.append(cond)
            groups[cond].append(c)
        branch_states: list[RuntimeState] = []
        for i, cond in enumerate(order):
            safe = _safe(cond, 40) or f"branch_{i}"
            branch_states.append(
                RuntimeState(
                    suffix=f"__cond{i}_{safe}",
                    components=groups[cond],
                    state={"kind": kind, "condition": cond, "branch_index": i},
                )
            )
        return branch_states

    ungated = [c for c in comps if not c.condition]
    gated: dict[str, list[ComponentRef]] = {}
    gated_order: list[str] = []
    for c in comps:
        if c.condition:
            if c.condition not in gated:
                gated[c.condition] = []
                gated_order.append(c.condition)
            gated[c.condition].append(c)

    dropped_total = 0
    if kind == "displayable":
        seen_pos: set[tuple[int, int, int]] = set()
        collapsed: list[ComponentRef] = []
        dropped = 0
        for c in ungated:
            key = (c.x, c.y, c.zorder)
            if key in seen_pos:
                dropped += 1
                continue
            seen_pos.add(key)
            collapsed.append(c)
        ungated = collapsed
        dropped_total = dropped

    states = []
    if ungated:
        state_meta: dict[str, Any] = {"kind": kind, "coverage": "registry-default"}
        if kind == "displayable" and dropped_total:
            state_meta["atl_frames_collapsed"] = dropped_total
        states.append(RuntimeState(suffix="", components=list(ungated), state=state_meta))
    for i, cond in enumerate(gated_order):
        safe = _safe(cond, 40) or f"cond_{i}"
        states.append(
            RuntimeState(
                suffix=f"__if_{safe}",
                components=list(ungated) + gated[cond],
                state={
                    "kind": kind,
                    "condition": cond,
                    "coverage": "registry-variant",
                    "base_components": len(ungated),
                },
            )
        )
    return states


def map_usages(
    image_defs: list[dict[str, Any]], usages: list[dict[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    """Attach every show/scene/hide site to the image(s) it references.

    A usage references images by tag (first name token) and, when the usage
    names a full image name, by exact name too.
    """
    by_tag: dict[str, list[str]] = defaultdict(list)
    by_name: set[str] = set()
    for d in image_defs:
        by_tag[d.get("tag", "")].append(d["name"])
        by_name.add(d["name"])

    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen: set[tuple[str, str, int]] = set()
    for u in usages:
        stmt = u.get("statement")
        if stmt not in ("show", "scene", "hide"):
            continue
        tag = u.get("tag")
        name = u.get("name")
        targets: set[str] = set()
        if name and name in by_name:
            targets.add(name)
        if tag:
            targets.update(by_tag.get(tag, []))
        if not targets:
            continue
        record = {
            "statement": stmt,
            "name": name,
            "tag": tag,
            "attributes": u.get("attributes", []),
            "layer": u.get("layer"),
            "zorder": u.get("zorder"),
            "source_file": u.get("source_file"),
            "line": u.get("line"),
            "label": u.get("label"),
            "at_list": u.get("at_list", []),
            "atl": bool(u.get("atl")),
        }
        for target in sorted(targets):
            key = (target, str(u.get("source_file")), int(u.get("line") or 0))
            if key in seen:
                continue
            seen.add(key)
            out[target].append(record)
    return out


def character_by_tag(characters: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Map image_tag -> character record (first wins)."""
    out: dict[str, dict[str, Any]] = {}
    for c in characters:
        tag = c.get("image_tag")
        if tag and tag not in out:
            out[tag] = c
    return out


def build_character_records(
    characters: list[dict[str, Any]],
    usages: list[dict[str, Any]],
    composite_summaries: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Runtime-authoritative character manifest records."""
    say_counts = Counter(
        u.get("speaker") for u in usages if u.get("statement") == "say" and u.get("speaker")
    )
    records = []
    for c in characters:
        tag = c.get("image_tag")
        variable = c.get("variable")
        tag_key = tag if isinstance(tag, str) else None
        records.append(
            {
                "variable": variable,
                "display_name": c.get("name"),
                "image_tag": tag,
                "dynamic": bool(c.get("dynamic")),
                "who_args_keys": c.get("who_args_keys", []),
                "dialogue_count": say_counts.get(variable, 0) if variable else 0,
                "composites": composite_summaries.get(tag_key, []) if tag_key else [],
                "speaker_variables": [variable] if variable else [],
            }
        )
    records.sort(key=lambda r: (-(r["dialogue_count"]), str(r["variable"])))
    return records


def build_scene_records(
    usages: list[dict[str, Any]], var_to_display: dict[str, str]
) -> list[dict[str, Any]]:
    """Associate say/show activity with the scene (background) active at the time.

    Usage records carry script order per file; scene statements anchor a scene
    (``None``-image scenes record as ``(clear)``). Says map their speaker
    variable to the character display name when known.
    """
    by_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for u in usages:
        if u.get("statement") in ("scene", "show", "say"):
            by_file[str(u.get("source_file"))].append(u)

    scenes: dict[tuple[str, str], dict[str, Any]] = {}
    for fn, items in by_file.items():
        items.sort(key=lambda u: (int(u.get("line") or 0), u.get("statement") != "scene"))
        current: str | None = None
        for u in items:
            stmt = u.get("statement")
            if stmt == "scene":
                name = u.get("name") or "(clear)"
                current = name
                rec = scenes.setdefault(
                    (fn, name),
                    {
                        "name": name,
                        "source_file": fn,
                        "line": u.get("line"),
                        "scene_count": 0,
                        "say_count": 0,
                        "shown_tags": set(),
                        "speaker_variables": set(),
                        "speakers": set(),
                    },
                )
                rec["scene_count"] += 1
                continue
            if current is None:
                continue
            key = (fn, current)
            if key not in scenes:
                continue
            rec = scenes[key]
            if stmt == "show":
                tag = u.get("tag")
                if tag:
                    rec["shown_tags"].add(tag)
            elif stmt == "say":
                spk = u.get("speaker")
                if not spk:
                    continue
                rec["say_count"] += 1
                rec["speaker_variables"].add(spk)
                display = var_to_display.get(spk)
                rec["speakers"].add(display or spk)

    out = []
    for rec in scenes.values():
        out.append(
            {
                "name": rec["name"],
                "source_file": rec["source_file"],
                "line": rec["line"],
                "scene_count": rec["scene_count"],
                "say_count": rec["say_count"],
                "shown_tags": sorted(rec["shown_tags"]),
                "speaker_variables": sorted(rec["speaker_variables"]),
                "speakers": sorted(rec["speakers"]),
            }
        )
    out.sort(key=lambda r: (r["source_file"], int(r["line"] or 0), r["name"]))
    return out


def merge_playthrough_states(
    composites: list[RuntimeComposite],
    state_records: list[dict[str, Any]],
    output_format: str = "webp",
) -> int:
    """Attach playthrough-captured states to their composites (in place).

    Each shard ``state`` record carries a tag, a full-stack fingerprint
    computed in the live engine, and the flattened resolved components. States
    whose fingerprint is already present for that composite (from defaults,
    attribute sets, or symbolic expansion) are skipped; new fingerprints are
    appended with ``coverage: "playthrough"`` and named after the fingerprint
    plus the recording speaker/label context. Tags unknown to the registry
    become new composites (dynamic names).

    Returns the number of states added.
    """
    by_tag: dict[str, RuntimeComposite] = {}
    for rec in composites:
        by_tag.setdefault(rec.tag, rec)
    used_suffixes: dict[str, set[str]] = {}
    for rec in composites:
        used_suffixes[rec.name] = {s.suffix for s in rec.states}

    added = 0
    for pt in state_records:
        tag = str(pt.get("tag", ""))
        fp = str(pt.get("fingerprint", ""))
        if not tag or not fp:
            continue
        target = by_tag.get(tag)
        if target is None:
            target = RuntimeComposite(
                name=tag,
                tag=tag,
                kind="playthrough",
                character=None,
                states=[],
                usages=[],
                components=pt.get("components", []),
                metadata={"renderable": True, "dynamic_name": True},
            )
            composites.append(target)
            by_tag[tag] = target
            used_suffixes[target.name] = set()
        existing = {s.state.get("fingerprint") for s in target.states}
        if fp in existing:
            continue
        comps = [to_component_ref(c) for c in pt.get("components", [])]
        comps = [c for c in comps if c.kind in RENDERABLE_KINDS]
        if not comps:
            continue
        suffix = f"__pt_{fp}"
        used = used_suffixes.setdefault(target.name, set())
        n = 2
        while suffix in used:
            suffix = f"__pt_{fp}_{n}"
            n += 1
        used.add(suffix)
        target.states.append(
            RuntimeState(
                suffix=suffix,
                components=comps,
                state={
                    "kind": target.kind,
                    "coverage": "playthrough",
                    "fingerprint": fp,
                    "attrs": pt.get("attrs", []),
                    "speaker": pt.get("speaker"),
                    "file": pt.get("file"),
                    "line": pt.get("line"),
                    "side_image": pt.get("side_image"),
                },
            )
        )
        added += 1
    return added


def plan_composites(
    shard: ShardData,
) -> tuple[list[RuntimeComposite], dict[str, list[dict[str, Any]]]]:
    """Plan renderable composites from the shard and map script usages.

    Returns the composites and, separately, per-tag composite summaries for
    the character manifest.
    """
    usages_by_name = map_usages(shard.image_defs, shard.usages)
    tags = character_by_tag(shard.characters)

    composites: list[RuntimeComposite] = []
    summaries: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for image_def in shard.image_defs:
        states = plan_states(image_def)
        if not states:
            # Nothing renderable (e.g. ParameterizedText) — still manifest it.
            composites.append(
                RuntimeComposite(
                    name=image_def["name"],
                    tag=image_def.get("tag", ""),
                    kind=image_def.get("kind", "displayable"),
                    character=None,
                    states=[],
                    usages=usages_by_name.get(image_def["name"], []),
                    components=image_def.get("components", []),
                    metadata={"renderable": False},
                )
            )
            continue
        tag = image_def.get("tag", "")
        char = tags.get(tag)
        rec = RuntimeComposite(
            name=image_def["name"],
            tag=tag,
            kind=image_def.get("kind", "displayable"),
            character=(char or {}).get("name") or (char or {}).get("variable"),
            states=states,
            usages=usages_by_name.get(image_def["name"], []),
            components=image_def.get("components", []),
            metadata={
                "renderable": True,
                "registry_class": image_def.get("class"),
                "groups": image_def.get("groups", {}),
                "layer_count": len(image_def.get("layers_meta", [])),
                "registry_files": image_def.get("files", []),
            },
        )
        composites.append(rec)
        summaries[tag].append(
            {
                "name": rec.name,
                "kind": rec.kind,
                "character": rec.character,
                "usages": len(rec.usages),
                "states": len(rec.states),
            }
        )
    return composites, summaries
