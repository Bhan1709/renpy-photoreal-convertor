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

import ast
import json
import re
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from converter.utility.immutability import freeze_mapping

from .fingerprint import composite_identity, pixel_fp
from .gui_filter import GUI_FILTER_MODES, classify_and_filter, is_gui_asset
from .integrity import (
    animation_metadata,
    apply_verdict,
    is_render_eligible,
    manifest_status,
    registered_sources,
    representative_components,
    standalone_metadata,
    summarize_records,
    suppression_reason,
    validate_state,
)
from .models import ComponentRef

RENDERABLE_KINDS = ("file", "image")
_COMPONENT_KINDS = ("file", "image", "displayable", "expression", "color", "unknown")

# Store values that count as "off" for truthy/falsy guard atoms (the shard
# stringifies overrides, so booleans arrive as "True"/"False").
_ART_GAP_FALSY = ("", "False", "None", "0", "0.0")

_ART_GAP_EXPLANATION = (
    "The screen has art for this dimension value - it renders in other "
    "states of the same composite - but this state's combination of values "
    "satisfies no guard that draws it, so the layer is missing from the "
    "render. Typically a game-script combination the art never covered "
    "(amXS1V1: head=1 + eyes=3 - there is no h1eyes3.png; the amSex1Replay "
    "label resets amXS1_head but not amXS1_eyes). The render is faithful "
    "to the game; the fix belongs to the game scripts."
)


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

    @property
    def identity(self) -> str:
        return str(
            self.metadata.get("composite_id")
            or composite_identity(
                self.name,
                self.kind,
                self.metadata.get("defined_at"),
                int(self.metadata.get("definition_ordinal", 0) or 0),
            )
        )


@dataclass
class ShardData:
    meta: dict[str, Any]
    image_defs: list[dict[str, Any]]
    usages: list[dict[str, Any]]
    characters: list[dict[str, Any]]
    errors: list[dict[str, Any]] = field(default_factory=list)
    # Lines that failed JSON parsing and were skipped. A salvaged shard (the
    # worker was killed mid-write) can lose records to truncation — the
    # count makes that loss measurable instead of silent.
    decode_errors: int = 0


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
    errors: list[dict[str, Any]] = []
    decode_errors = 0
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                # A killed worker truncates the final line; count the loss
                # so a salvaged shard's completeness stays measurable.
                decode_errors += 1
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
            elif rtype == "error":
                errors.append(rec)
    return ShardData(
        meta=meta,
        image_defs=image_defs,
        usages=usages,
        characters=characters,
        errors=errors,
        decode_errors=decode_errors,
    )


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
    zoom_y = comp.get("zoom_y")
    def _anchor(v: Any) -> float | None:
        # Preserve int vs float: float = fraction of the child size,
        # int = absolute pixels (mirrors renpy's position semantics).
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        return v

    xanchor = _anchor(comp.get("xanchor"))
    yanchor = _anchor(comp.get("yanchor"))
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
        xanchor=xanchor,
        yanchor=yanchor,
        zorder=int(comp.get("zorder", 0) or 0),
        flip_x=bool(comp.get("flip_x")),
        flip_y=bool(comp.get("flip_y")),
        alpha=float(alpha) if alpha is not None else None,
        zoom=float(zoom) if zoom is not None else None,
        zoom_y=float(zoom_y) if zoom_y is not None else None,
        crop=crop_tuple,
    )


def _fingerprint(components: list[ComponentRef]) -> str:
    """Hash the renderer's ordered visual stack, including equal-zorder order."""
    return pixel_fp(components)


def _mutually_exclusive_literal_conditions(conditions: list[str]) -> bool:
    """Prove alternatives without evaluating them or inventing combinations."""
    if len(conditions) < 2:
        return True
    axis: str | None = None
    values: list[Any] = []
    for condition in conditions:
        try:
            expression = ast.parse(condition, mode="eval").body
        except (SyntaxError, ValueError):
            return False
        if not (
            isinstance(expression, ast.Compare)
            and len(expression.ops) == 1
            and isinstance(expression.ops[0], ast.Eq)
            and len(expression.comparators) == 1
            and isinstance(expression.comparators[0], ast.Constant)
        ):
            return False
        current_axis = ast.dump(expression.left, include_attributes=False)
        if axis is None:
            axis = current_axis
        elif axis != current_axis:
            return False
        value = expression.comparators[0].value
        if any(value == previous for previous in values):
            return False
        values.append(value)
    return axis is not None


def _interaction_policy(
    image_def: Mapping[str, Any],
    registry_sources: Mapping[str, list[str]] | Mapping[str, set[str]],
) -> dict[str, Any]:
    """Describe control artwork that must not be baked into a screen.

    Fresh captures mark the exact interactive subtree. Older shards have no
    per-component ownership, but their screen AST scan already records
    ``control_assets``. Resolve those assets through the registry for a legacy
    fallback, and reject any source also used by a non-control ``add``/``image``
    guard: matching that occurrence by filename would be ambiguous.
    """
    if image_def.get("kind") != "screen":
        return {}
    controls = {str(value) for value in image_def.get("control_assets") or []}
    if not controls:
        return {}
    noncontrol = {
        str(guard.get("file") or "")
        for guard in image_def.get("art_guards") or []
        if guard.get("file")
    }
    sources: set[str] = set()
    images: set[str] = set()
    resolved_image_sources: dict[str, set[str]] = {}
    for name in sorted(controls):
        candidates = [name]
        if name not in registry_sources and name.split():
            candidates.append(name.split()[0])
        resolved = next(
            (set(registry_sources[candidate]) for candidate in candidates if candidate in registry_sources),
            None,
        )
        if resolved is None:
            sources.add(name)
            continue
        images.add(name)
        resolved_image_sources[name] = resolved
        sources.update(resolved)
    ambiguous = sources & noncontrol
    for name in images & noncontrol:
        ambiguous.update(resolved_image_sources.get(name) or set())
    sources.difference_update(ambiguous)
    return {
        "sources": sources,
        "ambiguous_sources": ambiguous,
        "images": images,
    }


def _interaction_policy_metadata(policy: Mapping[str, Any]) -> dict[str, Any]:
    """JSON-safe parent-level provenance used during playthrough replay."""
    if not policy:
        return {}
    metadata: dict[str, Any] = {
        "interaction_control_sources": sorted(policy.get("sources") or ()),
        "interaction_control_images": sorted(policy.get("images") or ()),
    }
    if policy.get("ambiguous_sources"):
        metadata["interaction_ambiguous_sources"] = sorted(
            policy["ambiguous_sources"]
        )
    return metadata


def _partition_interaction_components(
    kind: str,
    components: list[dict[str, Any]],
    policy: Mapping[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Return static, interactive, and legacy-ambiguous component occurrences."""
    if kind != "screen":
        return list(components), [], []
    policy = policy or {}
    control_sources = set(policy.get("sources") or ())
    ambiguous_sources = set(policy.get("ambiguous_sources") or ())
    kept: list[dict[str, Any]] = []
    interactive: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    for component in components:
        source = str(component.get("source") or "")
        if component.get("interactive"):
            # Execution provenance identifies this exact occurrence, even when
            # the same source also appears in a legitimate static add.
            interactive.append(component)
        elif source in ambiguous_sources:
            ambiguous.append(component)
        elif source in control_sources:
            interactive.append(component)
        else:
            kept.append(component)
    return kept, interactive, ambiguous


def _interaction_evidence(
    raw_components: list[dict[str, Any]],
    kept: list[dict[str, Any]],
    interactive: list[dict[str, Any]],
    ambiguous: list[dict[str, Any]],
) -> dict[str, Any]:
    """Explain every control removed from a static parent state."""
    if not interactive and not ambiguous:
        return {}
    execution = sum(bool(component.get("interactive")) for component in interactive)
    provenance = (
        "execution"
        if execution == len(interactive)
        else "control-assets"
        if execution == 0
        else "execution+control-assets"
    )
    metadata: dict[str, Any] = {
        "captured_component_count": len(raw_components),
        "interactive_components_stripped": len(interactive),
        "interactive_component_sources": sorted(
            {
                str(component.get("source") or "")
                for component in interactive
                if component.get("source")
            }
        ),
        "interactive_control_images": sorted(
            {
                str(component.get("nested_image") or "")
                for component in interactive
                if component.get("nested_image")
            }
        ),
        "interactive_capture_provenance": provenance,
    }
    if not kept and interactive:
        metadata.update(
            {
                "interaction_only": True,
                "renderable": False,
                "error": (
                    "screen state contains only retained interactive controls; "
                    "no static background is emitted"
                ),
            }
        )
    if ambiguous:
        metadata.update(
            {
                "interactive_control_ambiguous": True,
                "interaction_ambiguous_sources": sorted(
                    {
                        str(component.get("source") or "")
                        for component in ambiguous
                        if component.get("source")
                    }
                ),
                "renderable": False,
                "error": (
                    "legacy control artwork also appears as static screen art; "
                    "native screen retained because occurrence ownership is ambiguous"
                ),
            }
        )
    return metadata


def _refresh_interaction_roles(composites: list[RuntimeComposite]) -> None:
    """Aggregate state-level control decisions on each parent screen."""
    for rec in composites:
        if rec.kind != "screen":
            continue
        if any(
            state.state.get("interactive_control_ambiguous") for state in rec.states
        ):
            rec.metadata["interaction_ambiguous"] = True
        else:
            rec.metadata.pop("interaction_ambiguous", None)
        stripped = sum(
            bool(state.state.get("interactive_components_stripped"))
            for state in rec.states
        )
        if stripped:
            rec.metadata["interaction_states_stripped"] = stripped
        resolved = [
            state for state in rec.states if state.state.get("coverage") != "unresolved"
        ]
        if resolved and all(state.state.get("interaction_only") for state in resolved):
            rec.metadata["interaction_only"] = True
        else:
            rec.metadata.pop("interaction_only", None)


def plan_states(
    image_def: dict[str, Any],
    *,
    interaction_policy: Mapping[str, Any] | None = None,
) -> list[RuntimeState]:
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
    animation = animation_metadata(image_def)
    # One walk per definition, not per state verdict: every matched-rule
    # validate_state below would otherwise re-scan the definition's full
    # state list.
    definition_registered_sources = registered_sources(image_def)

    worker_states = image_def.get("states")
    if worker_states:
        states: list[RuntimeState] = []
        suppressed_states: list[RuntimeState] = []
        seen_fp: dict[str, str] = {}
        # Pixel-identical states dropped here are recorded as aliases so the
        # dropped attribute set still resolves to the kept file — otherwise a
        # scripted state would have neither its own output nor a pointer.
        state_aliases: dict[str, str] = {}
        # States the pipeline could not resolve without guessing: a dim is
        # assigned a value the walk cannot compute, so the store default
        # would be a fabrication. Reported, never rendered.
        unresolved: list[dict[str, Any]] = []
        empty_states: list[RuntimeState] = []
        used_suffixes: set[str] = set()
        for st in worker_states:
            if st.get("renderable") is False:
                # Unresolved: the state is real, but one of its dims is
                # assigned a value the walk could not compute. Dropped here
                # and counted — never rendered.
                unresolved.append(
                    {
                        "attrs": st.get("attrs") or [],
                        "state_tag": st.get("state_tag"),
                        "assumed_dims": st.get("assumed_dims") or [],
                    }
                )
                continue
            raw_components = list(st.get("components") or [])
            kept_components, interactive, ambiguous = _partition_interaction_components(
                kind, raw_components, interaction_policy
            )
            interaction_evidence = _interaction_evidence(
                raw_components, kept_components, interactive, ambiguous
            )
            comps = [to_component_ref(c) for c in kept_components]
            comps = [c for c in comps if c.kind in RENDERABLE_KINDS]
            comps = representative_components(comps, animation)
            attrs = st.get("attrs", [])
            state_tag = st.get("state_tag")
            # Name a state by EVERYTHING that distinguishes it: its attribute
            # set AND the variable combo that produced it. Say-derived states
            # share one attribute set across many sites while differing in
            # their overrides; naming by attrs alone made the collision
            # suffix grow without bound (`__ye10_2_3_4_5_6_7_8_9`).
            parts = ["_".join(_safe(a, 24) for a in attrs)]
            if state_tag:
                parts.append(_safe(str(state_tag), 80))
            base = "_".join(p for p in parts if p)[:80]
            suffix = f"__{base}" if base else ""
            n = 2
            while suffix in used_suffixes:
                # Bounded: always re-derive from `base`, never re-append to a
                # growing suffix.
                suffix = f"__{base}~{n}"
                n += 1
            used_suffixes.add(suffix)

            integrity = validate_state(
                image_def,
                st,
                comps,
                registered_sources_list=definition_registered_sources,
            )
            if not comps:
                # Resolved at runtime with nothing visible (all conditions
                # false at this site). Recorded, never rendered, and never
                # replaced by registry-default planning. An invalid verdict
                # still takes precedence when dimensions prove a bad stack.
                _tag_e = str(st.get("state_tag") or "")
                empty_meta: dict[str, Any] = {
                    "kind": kind,
                    "coverage": "empty",
                    "renderable": False,
                    "state_tag": st.get("state_tag"),
                    "symbolic_overrides": st.get("symbolic_overrides") or {},
                    "produced_by": st.get("produced_by") or [],
                }
                empty_meta.update(interaction_evidence)
                apply_verdict(empty_meta, integrity)
                empty_states.append(
                    RuntimeState(
                        suffix=f"__empty_{_safe(_tag_e, 80)}" if _tag_e else "__empty",
                        components=[],
                        state=empty_meta,
                    )
                )
                continue

            fp = _fingerprint(comps)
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
                              "missing_always_count", "produced_by", "grounded_by",
                              "progress_gated", "grounding"):
                if st.get(extra_key):
                    worker_state_meta[extra_key] = st[extra_key]
            if animation:
                worker_state_meta["animation_frame"] = animation.get(
                    "representative_frame"
                )
                worker_state_meta["animation_complete"] = False
            worker_state_meta.update(interaction_evidence)
            apply_verdict(worker_state_meta, integrity)
            planned = RuntimeState(
                suffix=suffix, components=comps, state=worker_state_meta
            )
            if not is_render_eligible(worker_state_meta):
                # Integrity precedes visual dedupe: an invalid stack cannot
                # become a canonical or hide a valid sibling with same pixels.
                suppressed_states.append(planned)
                continue
            if fp in seen_fp:
                # Identical full stack from a different attribute set: alias
                # it to the kept state instead of dropping it silently.
                _attrs = st.get("attrs") or []
                _tag = st.get("state_tag")
                if _attrs:
                    _sfx = f"__{'_'.join(_safe(a, 24) for a in _attrs)[:80]}"
                elif _tag:
                    _sfx = f"__{_safe(str(_tag), 80)}"
                else:
                    _sfx = "__base"
                state_aliases.setdefault(_sfx, seen_fp[fp])
                continue
            seen_fp[fp] = suffix
            states.append(planned)
        if state_aliases:
            # Report the aliases through the first kept state's metadata so
            # the manifest answers "which file does this attribute set map
            # to?" for a state that was pixel-identical to another.
            states[0].state["duplicate_state_aliases"] = dict(
                sorted(state_aliases.items())
            )
        combined = states + suppressed_states + empty_states
        if combined:
            if unresolved:
                combined[0].state["unresolved_states"] = unresolved
                # Kept under the old key too: the manifest is a published
                # artifact and downstream readers may still ask for it.
                combined[0].state["unreachable_states"] = unresolved
            return combined

        # The hook evaluated this definition and NOTHING renderable survived
        # (every state unresolved, or every state resolved to no visible
        # components). NEVER fall through to registry-default planning: the
        # raw registry components under declared defaults are exactly the
        # fabrication the unresolved contract forbids — teBlowjobReplay
        # rendered a defaults __base while all four walked states were
        # unresolved. Return the unresolved/empty states as first-class
        # non-renderable manifest records instead.
        out: list[RuntimeState] = []
        for rec_u in unresolved:
            _tag_u = str(rec_u.get("state_tag") or "")
            _attrs_u = [str(a) for a in (rec_u.get("attrs") or [])]
            _base_u = "_".join(
                p for p in ("_".join(_safe(a, 24) for a in _attrs_u), _safe(_tag_u, 80)) if p
            )[:80]
            out.append(
                RuntimeState(
                    suffix=f"__unresolved_{_base_u}" if _base_u else "__unresolved",
                    components=[],
                    state={
                        "kind": kind,
                        "coverage": "unresolved",
                        "renderable": False,
                        "attrs": _attrs_u,
                        "state_tag": rec_u.get("state_tag"),
                        "assumed_dims": rec_u.get("assumed_dims") or [],
                    },
                )
            )
        if out:
            return out
        # All worker states resolved to nothing visible: same rule — the
        # runtime truth is "no visible layers here", not "render defaults".
        return empty_states

    raw_components = list(image_def.get("components") or [])
    kept_components, interactive, ambiguous = _partition_interaction_components(
        kind, raw_components, interaction_policy
    )
    interaction_evidence = _interaction_evidence(
        raw_components, kept_components, interactive, ambiguous
    )
    comps = [to_component_ref(c) for c in kept_components]
    comps = representative_components(comps, animation)
    fileish = [c for c in comps if c.kind in RENDERABLE_KINDS]
    if not fileish:
        if interaction_evidence:
            empty_state_meta: dict[str, Any] = {
                "kind": kind,
                "coverage": "empty",
                "renderable": False,
                "symbolic_overrides": image_def.get("symbolic_overrides") or {},
            }
            empty_state_meta.update(interaction_evidence)
            apply_verdict(
                empty_state_meta, validate_state(image_def, empty_state_meta, [])
            )
            return [
                RuntimeState(
                    suffix="__empty_interactions",
                    components=[],
                    state=empty_state_meta,
                )
            ]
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
    alternatives_proven = _mutually_exclusive_literal_conditions(gated_order)
    for i, cond in enumerate(gated_order):
        safe = _safe(cond, 40) or f"cond_{i}"
        variant_meta: dict[str, Any] = {
            "kind": kind,
            "condition": cond,
            "coverage": "registry-variant",
            "base_components": len(ungated),
        }
        if not alternatives_proven:
            variant_meta.update(
                {
                    "coverage": "unresolved",
                    "renderable": False,
                    "unsupported_reason": (
                        "independent fallback conditions require runtime-resolved "
                        "combinations; a base-plus-one-condition sprite can omit "
                        "another active condition"
                    ),
                }
            )
        states.append(
            RuntimeState(
                suffix=f"__if_{safe}",
                components=list(ungated) + gated[cond],
                state=variant_meta,
            )
        )
    fallback_registered_sources = registered_sources(image_def)
    for planned in states:
        planned.state.update(interaction_evidence)
        raw_state = {
            **planned.state,
            "components": planned.components,
        }
        apply_verdict(
            planned.state,
            validate_state(
                image_def,
                raw_state,
                planned.components,
                registered_sources_list=fallback_registered_sources,
            ),
        )
        if animation:
            planned.state["animation_frame"] = animation.get("representative_frame")
            planned.state["animation_complete"] = False
    return states


def _unquote_expr(name: Any) -> str:
    """The image name of a `show expression "name"` style usage.

    Ren'Py records the expression SOURCE, so the usage's name arrives
    quoted: `"bgSideroomXmas"`. The registry stores the bare name, so the
    usage never matched and the image looked unused (usages: 0) even
    though the game shows it. Unwrap a quoted literal; anything else is
    returned unchanged (a dynamic expression names no single image)."""
    text = str(name or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1].strip()
    return text


def map_usages(
    image_defs: list[dict[str, Any]], usages: list[dict[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    """Attach every show/scene/hide site to the image(s) it references.

    A usage references images by tag (first name token) and, when the usage
    names a full image name, by exact name too. ``show_screen`` sites attach
    to their screen composite. ``show expression "name"`` names the image as
    a quoted literal — unwrapped here so the usage attaches to it.
    """
    by_tag: dict[str, list[str]] = defaultdict(list)
    by_name: set[str] = set()
    for d in image_defs:
        by_tag[d.get("tag", "")].append(d["name"])
        by_name.add(d["name"])

    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen: set[tuple[Any, ...]] = set()
    for u in usages:
        stmt = u.get("statement")
        if stmt not in ("show", "scene", "hide", "show_screen", "say"):
            continue
        tag = u.get("tag")
        name = u.get("name")
        targets: set[str] = set()
        for cand in (name, tag):
            bare = _unquote_expr(cand)
            if bare and bare in by_name:
                targets.add(bare)
        if tag:
            targets.update(by_tag.get(tag, []))
        if not targets:
            continue
        record = {
            "statement": stmt,
            "name": name,
            "tag": tag,
            "attributes": u.get("attributes", []),
            "cumulative_attrs": u.get("cumulative_attrs") or [],
            "layer": u.get("layer"),
            "zorder": u.get("zorder"),
            "source_file": u.get("source_file"),
            "line": u.get("line"),
            "label": u.get("label"),
            "at_list": u.get("at_list", []),
            "atl": bool(u.get("atl")),
        }
        for target in sorted(targets):
            key = (
                target,
                str(u.get("source_file")),
                int(u.get("line") or 0),
                stmt,
                tuple(str(value) for value in u.get("attributes") or ()),
                tuple(str(value) for value in u.get("cumulative_attrs") or ()),
            )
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


def _norm_key(s: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


# Asset folders that belong to the player character regardless of the display
# name ("You" lives under chars/player*, and its sprites are tagged you*).
_EXTRA_ALIASES = frozenset({"player", "playerfem", "playerghost", "you"})


def _character_aliases(characters: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """normalized alias -> character record (display name, name tokens,
    variable and the player-asset aliases)."""
    out: dict[str, dict[str, Any]] = {}
    for c in characters:
        names: set[str] = set()
        for k in (c.get("name"), c.get("variable")):
            if k:
                names.add(_norm_key(k))
        for tok in re.split(r"[^A-Za-z0-9]+", str(c.get("name") or "")):
            if tok:
                names.add(_norm_key(tok))
        if _norm_key(c.get("name")) == "you":
            names |= _EXTRA_ALIASES
        for n in names:
            if n and n not in out:
                out[n] = c
    return out


def resolve_character_owner(
    tag: str,
    sources: list[str],
    characters: list[dict[str, Any]],
    tags_map: dict[str, dict[str, Any]] | None = None,
) -> str | None:
    """Pick the owning character for a composite tag.

    Order (most specific first):
    1. exact image_tag match (e.g. ``am`` -> Amber)
    2. asset-folder alias: a path segment naming the character outside the
       background tree (``chars/amber/...`` or ``xxx/hazel/...``) — this also
       resolves ambiguous tags (``scXS1Eyes1`` lives under chars/scarlet)
    3. the tag's leading camel-case token naming the character
       (``amberIdle1`` -> Amber)
    4. tag-prefix with an upper/digit boundary (``amB``, ``amDinner``,
       ``youGhost`` -> Amber / You)
    """
    tags_map = tags_map if tags_map is not None else character_by_tag(characters)
    hit = tags_map.get(tag)
    if hit is not None:
        return hit.get("name") or hit.get("variable")

    aliases = _character_aliases(characters)

    # 2. asset-folder alias (backgrounds stay in shared). The winning alias
    # must own a strict MAJORITY of the components: mixed composites (parts
    # borrowed from several characters, e.g. the "ma" face composite) stay in
    # shared instead of being filed under whichever name sorts first.
    counts: dict[str, int] = {}
    total = 0
    for src in sources:
        parts = str(src).replace("\\", "/").split("/")
        if not parts or parts[0].lower() == "bgs":
            continue
        total += 1
        seen: set[str] = set()
        for seg in parts[:-1]:
            n = _norm_key(seg)
            if n in aliases and n not in seen:
                seen.add(n)
                rec = aliases[n]
                key = rec.get("name") or rec.get("variable") or ""
                counts[key] = counts.get(key, 0) + 1
    if counts:
        best = max(sorted(counts), key=lambda k: counts[k])
        if counts[best] * 2 > total:
            return best

    # 3. leading camel-case token of the tag
    first = re.split(r"[^A-Za-z0-9]+|(?<=[a-z0-9])(?=[A-Z])", tag)[0]
    n_first = _norm_key(first)
    if n_first in aliases:
        rec = aliases[n_first]
        return rec.get("name") or rec.get("variable")

    # 4. prefix with an upper/digit boundary (amB -> am)
    cands = [
        ct
        for ct in tags_map
        if tag.startswith(ct) and len(tag) > len(ct) and (tag[len(ct)].isupper() or tag[len(ct)].isdigit())
    ]
    if cands:
        best = max(sorted(cands), key=len)
        rec = tags_map[best]
        return rec.get("name") or rec.get("variable")
    return None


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


def _infer_playthrough_animations(composites: list[RuntimeComposite]) -> None:
    """Mark native frame animations exposed by repeated live captures.

    ATL definitions such as butterfly1 and cabins3Squirrel arrive with only a
    first-frame component. Multiple captures with no attributes or store
    overrides but different sources prove a temporal frame sequence, not
    alternative static dispatch conditions. The original displayable remains
    authoritative; a representative frame is provenance only.
    """
    for target in composites:
        if target.kind not in ("displayable", "playthrough") or target.metadata.get("animation"):
            continue
        frame_sequences: set[tuple[str, ...]] = set()
        for state in target.states:
            meta = state.state
            if meta.get("coverage") != "playthrough":
                continue
            if meta.get("attrs") or meta.get("symbolic_overrides"):
                continue
            sources = tuple(c.source for c in state.components if c.source)
            if sources:
                frame_sequences.add(sources)
        if len(frame_sequences) < 2:
            continue
        frames: list[str] = []
        for state in target.states:
            if state.state.get("coverage") != "playthrough":
                continue
            for component in state.components:
                if component.source and component.source not in frames:
                    frames.append(component.source)
        if len(frames) < 2:
            continue
        representative = next(
            (
                str(component.get("source"))
                for component in target.components
                if component.get("source")
            ),
            frames[0],
        )
        target.metadata["animation"] = {
            "frames": frames,
            "representative_frame": representative,
            "repeat": True,
            "role": "scene-overlay",
            "full_static_scene": False,
            "full_animation_exported": False,
        }
        target.metadata["standalone"] = {
            "standalone": True,
            "role": "scene-overlay",
        }


def _refresh_standalone_roles(
    composites: list[RuntimeComposite],
    definitions: dict[str, dict[str, Any]] | None = None,
) -> None:
    """Recompute nested-part roles after all execution witnesses are merged."""
    by_name = {rec.name: rec for rec in composites}
    definitions = definitions or {}
    for rec in composites:
        parents = rec.metadata.get("part_of") or []
        image_def = definitions.get(rec.name) or {
            "name": rec.name,
            "kind": rec.kind,
            "components": rec.components,
        }
        parent_sources: set[str] = set()
        parent_control_sources: set[str] = set()
        visual_only = bool(parents)
        for parent_name in parents:
            parent = by_name.get(str(parent_name))
            if parent is None:
                visual_only = False
                continue
            for state in parent.states:
                if is_render_eligible(state.state):
                    parent_sources.update(c.source for c in state.components)
            parent_visual_parts = set(parent.metadata.get("uses_images") or [])
            if rec.name not in parent_visual_parts:
                visual_only = False
                continue
            parent_control_sources.update(parent.metadata.get("control_assets") or [])
        standalone = standalone_metadata(
            image_def,
            rec.usages,
            list(parents),
            parent_sources,
            visual_only=visual_only,
            interactive=rec.name in parent_control_sources,
        )
        if standalone:
            rec.metadata["standalone"] = standalone
            for state in rec.states:
                state.state["standalone"] = dict(standalone)
                if standalone.get("standalone") is False:
                    state.state["renderable"] = False
        if rec.states and not rec.metadata.get("gui_filtered"):
            rec.metadata["renderable"] = any(
                is_render_eligible(state.state) for state in rec.states
            )
            if not rec.metadata["renderable"] and any(
                (state.state.get("integrity") or {}).get("status")
                in ("invalid-unreachable", "invalid-incomplete")
                for state in rec.states
            ):
                rec.metadata["integrity_suppressed"] = True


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
    by_tag: dict[str, list[RuntimeComposite]] = {}
    for rec in composites:
        by_tag.setdefault(rec.tag, []).append(rec)
    # Keyed by the RECORD, not the name: two definitions can share a name
    # (this shard yields two `peXS1` and two `q1cg3` composites), and a
    # name key let the second overwrite the first's reserved suffixes — the
    # playthrough states added to it could then collide.
    used_suffixes: dict[int, set[str]] = {
        id(rec): {s.suffix for s in rec.states} for rec in composites
    }
    # A nested child's hover/variant source may first appear in a later witness
    # shard than its parent's state. Pre-scan every witness so legacy control
    # policy covers the child's complete execution-known source set before any
    # parent is partitioned or fingerprinted.
    witness_sources: dict[str, set[str]] = defaultdict(set)
    for pt in state_records:
        tag = str(pt.get("tag") or "")
        if not tag:
            continue
        for component in pt.get("components") or []:
            source = component.get("source")
            if source:
                witness_sources[tag].add(str(source))

    added = 0
    for pt in state_records:
        tag = str(pt.get("tag", ""))
        if not tag:
            continue
        candidates = by_tag.get(tag) or []
        if (
            not candidates
            and len(tag) >= 2
            and tag[0] == tag[-1]
            and tag[0] in ('"', "'")
        ):
            # `show expression "registeredImage"` is captured with the
            # expression's quotes in the scene-list tag. Resolve it only when
            # the unquoted registry image exists; quoted direct-file names
            # must remain independent dynamic composites.
            unquoted = tag[1:-1]
            registered = by_tag.get(unquoted) or []
            if registered:
                tag = unquoted
                candidates = registered
        target: RuntimeComposite | None = candidates[0] if candidates else None
        ambiguous_attachment = len(candidates) > 1
        if len(candidates) > 1 and pt.get("file") and isinstance(pt.get("line"), int):
            line = int(pt["line"])
            file = pt.get("file")

            def _site_distance(record: RuntimeComposite, *, _line=line, _file=file) -> int:
                distances = [
                    abs(int(usage.get("line") or 0) - _line)
                    for usage in record.usages
                    if usage.get("source_file") == _file
                    and isinstance(usage.get("line"), int)
                ]
                return min(distances, default=10**9)

            target = min(candidates, key=_site_distance)
            ambiguous_attachment = False
        if target is None:
            defined_at = {
                key: pt.get(key)
                for key in ("file", "line")
                if pt.get(key) is not None
            }
            target = RuntimeComposite(
                name=tag,
                tag=tag,
                kind="playthrough",
                character=None,
                states=[],
                usages=[],
                components=pt.get("components", []),
                metadata={
                    "renderable": True,
                    "dynamic_name": True,
                    "defined_at": defined_at,
                    "composite_id": composite_identity(
                        tag, "playthrough", defined_at, 0
                    ),
                },
            )
            composites.append(target)
            by_tag.setdefault(tag, []).append(target)
            used_suffixes[id(target)] = set()
        raw_components = list(pt.get("components") or [])
        control_images = set(target.metadata.get("interaction_control_images") or ())
        control_images.update(
            name
            for name in target.metadata.get("control_assets") or ()
            if name in witness_sources and name in by_tag
        )
        control_sources = set(target.metadata.get("interaction_control_sources") or ())
        for image_name in control_images:
            control_sources.update(witness_sources.get(image_name) or ())
        ambiguous_sources = set(target.metadata.get("interaction_ambiguous_sources") or ())
        control_sources.difference_update(ambiguous_sources)
        if target.kind == "screen":
            target.metadata["interaction_control_images"] = sorted(control_images)
            target.metadata["interaction_control_sources"] = sorted(control_sources)
        kept_components, interactive, ambiguous = _partition_interaction_components(
            target.kind,
            raw_components,
            {
                "sources": control_sources,
                "ambiguous_sources": ambiguous_sources,
                "images": control_images,
            },
        )
        interaction_evidence = _interaction_evidence(
            raw_components, kept_components, interactive, ambiguous
        )
        # Witness shards are durable execution evidence, but their historical
        # hash algorithm is not. Recompute from the STATIC captured stack so a
        # stripped parent cannot reuse the old control-baked output identity.
        #
        # The dedupe fingerprint must share the PLANNED-state basis: worker
        # fingerprints hash the RENDERABLE ComponentRef stack (colors/text/
        # displayable placeholders stripped, ATL frames collapsed), while the
        # old witness fp hashed raw dicts of ALL kinds — any stack containing
        # a non-renderable component (i.e. every screen) hashed differently
        # on the two paths and NEVER deduped against the introspection state
        # that renders the same pixels, so every such witness was re-rendered
        # and only the byte sweep cleaned up the duplication afterwards. The
        # state's own components below stay uncollapsed: the frame-sequence
        # inference needs the raw per-capture stacks.
        _fp_comps = [to_component_ref(c) for c in kept_components]
        _fp_comps = [c for c in _fp_comps if c.kind in RENDERABLE_KINDS]
        _fp_comps = representative_components(
            _fp_comps, target.metadata.get("animation")
        )
        fp = _fingerprint(_fp_comps)
        existing = {
            (
                s.state.get("fingerprint"),
                tuple(sorted(str(a) for a in (s.state.get("attrs") or []))),
                tuple(
                    sorted(
                        (str(k), str(v))
                        for k, v in (s.state.get("symbolic_overrides") or {}).items()
                    )
                ),
            )
            for s in target.states
            if is_render_eligible(s.state)
            or s.state.get("interaction_only")
            or s.state.get("interactive_control_ambiguous")
        }
        relevant_vars = set().union(
            *(set(s.state.get("symbolic_overrides") or {}) for s in target.states)
        )
        playthrough_overrides = {
            str(k): v
            for k, v in (pt.get("symbolic_overrides") or {}).items()
            if str(k) in relevant_vars
        }
        dedupe_key = (
            fp,
            tuple(sorted(str(a) for a in (pt.get("attrs") or []))),
            tuple(sorted(playthrough_overrides.items())),
        )
        if dedupe_key in existing:
            continue
        comps = [to_component_ref(c) for c in kept_components]
        comps = [c for c in comps if c.kind in RENDERABLE_KINDS]
        if (
            not comps
            and target.kind != "playthrough"
            and not interaction_evidence
        ):
            continue
        suffix = f"__pt_{fp}"
        used = used_suffixes.setdefault(id(target), set())
        n = 2
        while suffix in used:
            suffix = f"__pt_{fp}_{n}"
            n += 1
        used.add(suffix)
        state_meta = {
            "kind": target.kind,
            "coverage": "playthrough",
            "fingerprint": fp,
            "attrs": pt.get("attrs", []),
            "speaker": pt.get("speaker"),
            "file": pt.get("file"),
            "line": pt.get("line"),
            "label": pt.get("label"),
            "side_image": pt.get("side_image"),
            "symbolic_overrides": playthrough_overrides,
        }
        if ambiguous_attachment:
            # A witness attached to the FIRST candidate of several duplicate
            # definitions without site evidence: the attribution is
            # shard-order dependent, so record it instead of presenting it
            # as site-proven.
            state_meta["attachment"] = "first-candidate"
        state_meta.update(interaction_evidence)
        pseudo_definition = {
            "name": target.name,
            "tag": target.tag,
            "kind": target.kind,
            "components": target.components,
            "animation": target.metadata.get("animation"),
        }
        raw_state = {**state_meta, **pt}
        apply_verdict(
            state_meta, validate_state(pseudo_definition, raw_state, comps)
        )
        if not comps:
            state_meta["renderable"] = False
            state_meta.setdefault(
                "error", "native empty displayable (no resolved visual components)"
            )
        if target.metadata.get("standalone"):
            state_meta["standalone"] = dict(target.metadata["standalone"])
            if state_meta["standalone"].get("standalone") is False:
                state_meta["renderable"] = False
        target.states.append(
            RuntimeState(suffix=suffix, components=comps, state=state_meta)
        )
        if not comps and all(not state.components for state in target.states):
            target.metadata["renderable"] = False
        if is_render_eligible(state_meta):
            # A raw definition with only unresolved states was initially marked
            # non-renderable. A real execution witness supplies the missing
            # visual evidence and must revive the composite for rendering.
            target.metadata["renderable"] = True
            target.metadata.pop("all_states_unresolved", None)
        added += 1
    # A witness can make a previously dormant part visible in its parent.
    # Recompute roles only after every shard has been merged so parent sources
    # include all playthrough states.
    _refresh_standalone_roles(composites)
    _refresh_interaction_roles(composites)
    _infer_playthrough_animations(composites)
    return added


def _static_asset_sources(
    image_def: dict[str, Any], registry_sources: dict[str, list[str]]
) -> tuple[list[str], list[str]]:
    """Resolve a definition's ``uses_images`` to actual component paths.

    ``uses_images`` are IMAGE NAMES (``combatGhost``, ``navButL``), never
    paths, so feeding them to the classifier as asset sources could never
    match a GUI root — it only inflated the asset total and, by breaking
    the all-components-are-GUI test, flipped four gameplay screens to
    ``mixed``.  Resolving each name through the registry yields the paths
    the classifier can actually judge.  Names that resolve to nothing are
    returned separately: they are still evidence the screen references
    something, but they must not feed the asset ratio.
    """
    resolved: list[str] = []
    unresolved: list[str] = []
    for name in image_def.get("uses_images") or []:
        sources = registry_sources.get(str(name))
        if sources:
            resolved.extend(sources)
        else:
            unresolved.append(str(name))
    return resolved, unresolved


def plan_composites(
    shard: ShardData,
    gui_filter: str = "off",
) -> tuple[list[RuntimeComposite], dict[str, list[dict[str, Any]]]]:
    """Plan renderable composites from the shard and map script usages.

    ``gui_filter`` is the opt-in GUI/UI mode documented in
    :mod:`converter.composite.gui_filter`.  Classification is always run and
    recorded under ``metadata["gui"]``; only the chosen mode actually marks
    a composite non-renderable, and the manifest keeps every state either
    way (a filtered composite is a *named decision*, not a silent drop).

    Returns the composites and, separately, per-tag composite summaries for
    the character manifest.
    """
    gui_filter = str(gui_filter or "off").strip().lower()
    if gui_filter not in GUI_FILTER_MODES:
        raise ValueError(
            "gui filter mode must be one of: " + ", ".join(GUI_FILTER_MODES)
        )
    usages_by_name = map_usages(shard.image_defs, shard.usages)
    tags = character_by_tag(shard.characters)
    gui_screen_names = tuple(shard.meta.get("gui_screen_names") or ())
    # Screen-name -> eval-error tail: a screen whose compiled function
    # raised (missing store default) produces zero states, and the honest
    # skip reason is the exception - not "no visible layers under game
    # defaults", which is a different decision entirely.
    screen_eval_errors: dict[str, str] = {}
    for _err in shard.errors:
        _where = str(_err.get("where") or "")
        if _where.startswith("screen-eval:"):
            _lines = str(_err.get("error") or "").strip().splitlines()
            screen_eval_errors[_where.split(":", 1)[1]] = (
                _lines[-1][:200] if _lines else "evaluation failed"
            )
    # Image name -> that image's own component paths: what lets a screen's
    # STATIC references be judged as assets instead of dead names.
    registry_sources: dict[str, list[str]] = {}
    for image_def in shard.image_defs:
        name = str(image_def.get("name", ""))
        if not name:
            continue
        sources = [
            str(c.get("source"))
            for c in image_def.get("components") or []
            if isinstance(c, dict) and c.get("source")
        ]
        sources.extend(str(f) for f in image_def.get("files") or [])
        for st in image_def.get("states") or []:
            for c in st.get("components") or []:
                if isinstance(c, dict) and c.get("source"):
                    sources.append(str(c.get("source")))
        registry_sources[name] = sources

    def _classify(image_def: dict[str, Any], sources: list[str]) -> Any:
        defined_at = image_def.get("defined_at")
        static, _unresolved = _static_asset_sources(image_def, registry_sources)
        return classify_and_filter(
            name=str(image_def.get("name", "")),
            kind=str(image_def.get("kind", "displayable")),
            defined_at=defined_at if isinstance(defined_at, dict) else None,
            sources=sources,
            action_classes=image_def.get("action_classes") or (),
            gui_screen_names=gui_screen_names,
            fallback_sources=static,
            control_sources=image_def.get("control_assets") or (),
            mode=gui_filter,
        )

    composites: list[RuntimeComposite] = []
    summaries: dict[str, list[dict[str, Any]]] = defaultdict(list)
    definition_ordinals: dict[str, int] = defaultdict(int)
    for image_def in shard.image_defs:
        definition_name = str(image_def.get("name", ""))
        definition_ordinal = definition_ordinals[definition_name]
        definition_ordinals[definition_name] += 1
        composite_id = composite_identity(
            definition_name,
            str(image_def.get("kind", "displayable")),
            image_def.get("defined_at"),
            definition_ordinal,
        )
        interaction_policy = _interaction_policy(image_def, registry_sources)
        states = plan_states(image_def, interaction_policy=interaction_policy)
        if not states:
            # Nothing renderable (e.g. ParameterizedText) — still manifest
            # it, with the honest reason: a screen whose evaluation raised,
            # a composite whose every state is unresolved, and a composite
            # whose components are all hidden under game defaults are three
            # different decisions (the generator reports them separately).
            raw_sources = [
                str(c.get("source"))
                for c in image_def.get("components") or []
                if isinstance(c, dict) and c.get("source")
            ]
            verdict = _classify(image_def, raw_sources)
            _meta: dict[str, Any] = {
                "renderable": False,
                "gui": dict(verdict.as_dict(), mode=gui_filter),
                **({"gui_filtered": True} if verdict.filtered else {}),
            }
            _name = str(image_def.get("name", ""))
            if _name in screen_eval_errors:
                _meta["screen_eval_failed"] = screen_eval_errors[_name]
            elif image_def.get("states") and all(
                st.get("renderable") is False
                for st in image_def.get("states") or []
            ):
                _meta["all_states_unresolved"] = True
            _meta["definition_ordinal"] = definition_ordinal
            _meta["composite_id"] = composite_id
            _meta.update(_interaction_policy_metadata(interaction_policy))
            composites.append(
                RuntimeComposite(
                    name=image_def["name"],
                    tag=image_def.get("tag", ""),
                    kind=image_def.get("kind", "displayable"),
                    character=None,
                    states=[],
                    usages=usages_by_name.get(image_def["name"], []),
                    components=image_def.get("components", []),
                    metadata=_meta,
                )
            )
            continue
        tag = image_def.get("tag", "")
        char = tags.get(tag)
        sources = list(image_def.get("files") or [])
        for st in image_def.get("states") or []:
            for c in st.get("components") or []:
                src = c.get("source")
                if src:
                    sources.append(src)
        # The definition's OWN components are classification evidence even
        # when the files and states contributed nothing: an ATL displayable
        # (`image navButL:` — the quick-menu's gui/nav corner art) has no
        # registry files and no walk states, and skipping its components
        # classified it "unknown", which no filter mode can reach.
        for c in image_def.get("components") or []:
            src = c.get("source")
            if src:
                sources.append(src)
        verdict = _classify(image_def, sources)
        _static_resolved, _static_unresolved = _static_asset_sources(
            image_def, registry_sources
        )
        animation = animation_metadata(image_def)
        rec = RuntimeComposite(
            name=image_def["name"],
            tag=tag,
            kind=image_def.get("kind", "displayable"),
            character=resolve_character_owner(tag, sources, shard.characters, tags) or (
                (char or {}).get("name") or (char or {}).get("variable")
            ),
            states=states,
            usages=usages_by_name.get(image_def["name"], []),
            components=image_def.get("components", []),
            metadata={
                "renderable": True,
                "gui": dict(verdict.as_dict(), mode=gui_filter),
                "groups": image_def.get("groups", {}),
                "layer_count": len(image_def.get("layers_meta", [])),
                "registry_files": image_def.get("files", []),
                "uses_images": image_def.get("uses_images") or [],
                "nested_images": image_def.get("nested_images") or [],
                "control_assets": image_def.get("control_assets") or [],
                "defined_at": image_def.get("defined_at"),
                "definition_ordinal": definition_ordinal,
                "composite_id": composite_id,
                "site_kind": image_def.get("site_kind"),
                # Progress-gated (persistent-click) states dropped because
                # their path never scene-grounded the variables the script
                # always initializes — the headless gallery previews.
                "progress_gated_dropped": int(
                    image_def.get("progress_gated_dropped", 0) or 0
                ),
            },
        )
        rec.metadata.update(_interaction_policy_metadata(interaction_policy))
        if animation:
            rec.metadata["animation"] = animation
            for planned in states:
                planned.state["animation_role"] = animation.get("role")
        if _static_unresolved:
            # Image names that resolve to nothing in the registry are still
            # references, but they are NOT asset paths: keeping them out of
            # the asset ratio is what makes the verdict computable.
            rec.metadata["static_references"] = sorted(set(_static_unresolved))
        if states and all(
            st.state.get("renderable") is False for st in states
        ):
            # Every planned state is non-renderable (all unresolved, or all
            # runtime-empty): the composite is not rendered and the registry
            # defaults are never substituted. The records stay first-class
            # in the manifest with their dims and provenance.
            rec.metadata["renderable"] = False
            if any(st.state.get("coverage") == "unresolved" for st in states):
                rec.metadata["all_states_unresolved"] = True
        if (
            not verdict.filtered
            and verdict.gui_assets
            and gui_filter in ("assets", "all")
        ):
            # Component-level filtering (the "components" half of the GUI
            # filter): a mixed composite keeps its states but loses the
            # gui/-root layers — the game draws those from the unconverted
            # originals, so baking them into the replacement would be
            # wrong. Recorded, never silent.
            #
            # A state whose EVERY component is gui/ art has nothing left.
            # Stripping it would render an empty file; keeping it would
            # bake the overlay in after all. The state is dropped and
            # counted, and when that leaves the composite without any
            # state the composite becomes a non-renderable record with the
            # stripping reason — the gameplay guard protected journal,
            # interactUI and friends by category, and stripping then
            # neutralized them anyway: 14 composites / 33 states rendered
            # as empty files with no decision recorded anywhere.
            _stripped = 0
            _emptied: list[dict[str, Any]] = []
            _kept_states: list[RuntimeState] = []
            strip_registered_sources = registered_sources(image_def)
            for st in states:
                kept = [c for c in st.components if not is_gui_asset(c.source)]
                if len(kept) == len(st.components):
                    _kept_states.append(st)
                    continue
                if not kept:
                    _emptied.append(
                        {
                            "suffix": st.suffix,
                            "state_tag": st.state.get("state_tag"),
                            "components": len(st.components),
                        }
                    )
                    continue
                _removed = len(st.components) - len(kept)
                _stripped += _removed
                st.components = kept
                # Re-run integrity after GUI stripping: removing a UI layer
                # must not silently turn a previously valid stack into an
                # incomplete character export.
                apply_verdict(
                    st.state,
                    validate_state(
                        image_def,
                        st.state,
                        kept,
                        registered_sources_list=strip_registered_sources,
                    ),
                )
                # component_count was derived pre-strip; the fingerprint
                # stays the state's IDENTITY (it keys playthrough dedupe),
                # so only the count is refreshed.
                st.state["component_count"] = len(kept)
                st.state["gui_components_stripped"] = _removed
                _kept_states.append(st)
            if _stripped or _emptied:
                _stripped += sum(int(e["components"]) for e in _emptied)
                rec.metadata["gui_components_stripped"] = _stripped
                if _emptied:
                    rec.metadata["gui_states_emptied"] = _emptied
                # The rebind that updates the RECORD, not just this local:
                # RuntimeComposite.states was built from the pre-strip list,
                # so summaries and render tasks kept rendering the emptied
                # states.
                states = _kept_states
                rec.states = states
            if not states:
                rec.metadata["renderable"] = False
                rec.metadata["gui_emptied"] = True
        if verdict.filtered:
            # Keep the real states and metadata: the generator writes a
            # "filtered" record so the manifest explains what was skipped.
            rec.metadata["renderable"] = False
            rec.metadata["gui_filtered"] = True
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

    # Screen compositions consume their image parts: a part that is never
    # shown directly (no show/scene usage of its own) belongs to the bigger
    # screen composite — documented in the manifest with `part_of`, not
    # rendered as a standalone sprite.
    #
    # The same rule holds for an image another image DRAWS: a layered image
    # may use another image as one of its layers (`layeredimage bgHome: if
    # ...: "homeFurniture"`). That referenced image is a part of the
    # bigger composite — it is never displayed on its own.
    part_of: dict[str, list[str]] = defaultdict(list)
    for rec in composites:
        if rec.kind == "screen":
            for nm in rec.metadata.get("uses_images") or []:
                part_of[nm].append(rec.name)
    for rec in composites:
        for nm in rec.metadata.get("nested_images") or []:
            part_of[nm].append(rec.name)
    if part_of:
        for rec in composites:
            if rec.name in part_of and not _shown_directly(rec.usages):
                rec.metadata["part_of"] = sorted(set(part_of[rec.name]))
                # Existing nested images keep their standalone behavior for
                # schema/runtime-substitution compatibility. Explicit role
                # overrides below handle nested-only parts such as makeup.
                if not rec.states:
                    rec.metadata["renderable"] = False

    definitions = {str(d.get("name")): d for d in shard.image_defs}
    _refresh_standalone_roles(composites, definitions)
    _refresh_interaction_roles(composites)
    return composites, summaries


def _shown_directly(usages: list[dict[str, Any]]) -> bool:
    """True when any usage actually displays the image (show/scene)."""
    return any(u.get("statement") in ("show", "scene") for u in usages)


def _art_gap_atoms(g: dict[str, Any]) -> list[tuple[str, str, str]]:
    """A guard's atoms, with `== / != True/False` normalized.

    A boolean comparison is a MODE SWITCH, not an enumerated value: the
    game writes `if zoomActive == False:` for the un-zoomed variant the
    same way it writes `if head == 2:` for the head-2 art. Only the latter
    is a gap candidate, so boolean atoms are folded into truthy/falsy on
    the host side too (the hook already emits them normalized; older
    shards carry `==`)."""
    out: list[tuple[str, str, str]] = []
    for op, var, val in g.get("atoms") or []:
        var_s, val_s = str(var), str(val)
        if val_s in ("True", "False") and op in ("==", "!="):
            if op == "==":
                out.append(("truthy" if val_s == "True" else "falsy", var_s, ""))
            else:
                out.append(("falsy" if val_s == "True" else "truthy", var_s, ""))
        else:
            out.append((op, var_s, val_s))
    return out


def _art_gap_findings(idef: dict[str, Any]) -> list[dict[str, Any]]:
    """Rendered states of one screen whose dim value has no art HERE.

    The hook statically maps every ``add`` to its if/showif guards
    (``art_guards``). A state has an art gap when it holds a value of a
    dimension that some guard draws art for (and that art rendered in some
    observed state of this screen), while the state's own render contains
    NO art from any guard carrying that value atom - the layer is provably
    absent from the render (amXS1V1: head=1 + eyes=3 draws no eye layer;
    h1eyes3.png does not exist).

    The suppression is RENDER-grounded, not store-grounded: a state whose
    overrides projection omits a variable (head untracked) still contains
    the art the eval store actually drew for the value, so it is not
    flagged. Guards the state blocks only through truthy/falsy atoms are
    excluded: a False flag hiding art (bra off, photo UI closed) is
    intended mode switching, not a gap. Guards with unjudgeable atoms
    (>=, or-chains, calls) are skipped entirely - never flag a gap that
    cannot be justified."""
    guards = idef.get("art_guards") or []
    states = [
        st
        for st in (idef.get("states") or [])
        if st.get("renderable") is not False
    ]
    if not guards or not states:
        return []
    # A guard only counts as "the game has art for this value" when its art
    # actually rendered in some observed state of this screen: the art is
    # real and reachable, so a state that holds the value but shows none of
    # it is a genuine gap, not a missing file.
    rendered: set[str] = set()
    for st in states:
        for c in st.get("components") or []:
            if isinstance(c, dict):
                src = c.get("source")
                if isinstance(src, str):
                    rendered.add(src)
    # Value atom -> the guards that draw art for it (boolean comparisons
    # normalized to truthy/falsy: they are mode switches, not values).
    guards_by_value: dict[tuple[str, str], list[Any]] = {}
    for g in guards:
        for op, var, val in _art_gap_atoms(g):
            if op == "==":
                guards_by_value.setdefault((var, val), []).append(g)
    if not guards_by_value:
        return []
    findings: list[dict[str, Any]] = []
    for st in states:
        ov = {
            str(k): str(v)
            for k, v in (st.get("symbolic_overrides") or {}).items()
        }
        own_files = {
            c.get("source")
            for c in st.get("components") or []
            if isinstance(c, dict) and isinstance(c.get("source"), str)
        }
        for g in guards:
            art = str(g.get("file") or "")
            if not art or art not in rendered:
                continue
            matched = [
                (var, val)
                for op, var, val in _art_gap_atoms(g)
                if op == "==" and ov.get(var) == val
            ]
            if not matched:
                continue
            # The state's render must contain NO art attributed to this
            # value: any guard carrying the same value atom whose file the
            # state already draws means the value's layer (or an
            # equivalent) is present.
            value_arts = {
                str(g2.get("file") or "")
                for pair in matched
                for g2 in guards_by_value.get(pair, ())
            }
            value_arts.discard("")
            if value_arts & own_files:
                continue
            blocked: list[dict[str, Any]] = []
            justifiable = True
            for op, var, val in _art_gap_atoms(g):
                cur = ov.get(var)
                if op == "==":
                    ok = cur == val
                elif op == "!=":
                    ok = cur != val
                elif op == "truthy":
                    ok = cur is not None and cur not in _ART_GAP_FALSY
                elif op == "falsy":
                    ok = cur is None or cur in _ART_GAP_FALSY
                else:
                    justifiable = False
                    break
                if not ok and op in ("==", "!="):
                    blocked.append({"op": op, "var": var, "value": val})
            # Truthy/falsy-only blockers: intended mode switching.
            if not justifiable or not blocked:
                continue
            sites: list[str] = []
            for pb in st.get("produced_by") or []:
                loc = "{}:{}".format(
                    pb.get("label") or pb.get("file"), pb.get("line")
                )
                if loc not in sites:
                    sites.append(loc)
            findings.append(
                {
                    "composite": idef.get("name"),
                    "tag": idef.get("tag") or idef.get("name"),
                    "art": art,
                    "guard": g.get("raw"),
                    "value_dims": [
                        {"var": var, "value": val} for var, val in matched
                    ],
                    "blocked_by": blocked,
                    "state_tag": st.get("state_tag"),
                    "sites": sites[:6],
                }
            )
    return findings


def build_unresolved_review(
    shard: ShardData, records: list[dict[str, Any]]
) -> dict[str, Any]:
    """Diagnose everything the pipeline could not render, for human review.

    Three classes land here:

    - unresolved STATES: the walk could not compute a dimension's store
      value, so the state is real but was never rendered (the hook records
      them with ``renderable: false`` and the manifest keeps them);
    - screen-evaluation ERRORS: a screen the export could not evaluate at all;
    - MISSING components: states whose source files do not exist in the
      staged game (rendered without them when possible, skipped when the
      missing file was the only layer).

    Unresolved states whose tag received playthrough captures (Mode 2
    engine-resolved stacks) are LINKED to those captures: the capture is a
    real rendering of that tag during actual play, so a downstream consumer
    can substitute it where the static state stayed unresolved.
    """
    # Human-readable diagnoses for the screen evaluations the export could not
    # complete. Keyed by the screen name from the shard's error records; a name
    # missing from this map falls back to a generic entry in the review file.
    _SCREEN_ERROR_DIAGNOSES: Mapping[str, str] = cast(
        Mapping[str, str],
        freeze_mapping({
        "_image_attributes": (
            "Ren'Py's own developer screen (renpy/common/_developer/developer.rpym). "
            "It reads the scene lists' 'bottom' layer, which does not exist in the "
            "headless export context. Not a game composite - no action needed."
        ),
        "dndInteractionUI": (
            "A screen condition reads 'dndCurrentAdventure', which the game "
            "defines only after a D&D adventure starts; at export time the store "
            "has no value and the evaluation raises NameError. Human review: "
            "confirm the intended game-start value and add a 'default' statement."
        ),
        "tilePuzzle": (
            "A screen condition reads 'randomPuzzle', which the game defines only "
            "inside the puzzle label; at export time the evaluation raises "
            "NameError. The tile composites (tile1-tile7, tileEnd) are resolved "
            "from the walked label path instead."
        ),
        }),
    )

    _UNRESOLVED_CAUSES: Mapping[str, str] = cast(
        Mapping[str, str],
        freeze_mapping({
        "condition-coupled-default": (
            "An ungrounded dimension's declared default provably suppresses a "
            "layer the site's own condition family selects (see evidence). The "
            "store value is a guess, so the state is recorded but never rendered."
        ),
        "store-value-unknown": (
            "The walked path holds no value for these dimensions - typically "
            "after a 'clear the CG' run of 0/False assignments, where the "
            "un-cleared dims are leftovers of the previous scene and a "
            "fresh-seed path cannot know them without cross-label dataflow. "
            "Substituting defaults or values observed at other sites would "
            "fabricate a state, so the state is recorded but never rendered."
        ),
        }),
    )
    unresolved: list[dict[str, Any]] = []
    resolved_by_twin = 0
    # Playthrough captures keyed by tag: an engine-resolved stack recorded
    # during actual play is the ground-truth substitute for a static state
    # the walk could not ground.
    pt_by_tag: dict[str, list[dict[str, Any]]] = {}
    for rec in records:
        for st in rec.get("states") or []:
            meta = st.get("state") or {}
            if meta.get("coverage") != "playthrough":
                continue
            pt_by_tag.setdefault(str(rec.get("tag") or rec.get("name")), []).append(
                {
                    "suffix": st.get("suffix"),
                    "attrs": meta.get("attrs") or [],
                    "file": meta.get("file"),
                    "line": meta.get("line"),
                }
            )
    for idef in shard.image_defs:
        states = idef.get("states") or []
        if not any(st.get("renderable") is False for st in states):
            continue
        # A state whose attribute set already has a GROUNDED, renderable
        # sibling is resolved for downstream purposes: the grounded state
        # renders for that attribute set. It needs no human attention and
        # stays out of the review list (counted separately).
        grounded_attr_sets = {
            tuple(st.get("attrs") or [])
            for st in states
            if st.get("symbolic_overrides") and st.get("renderable", True)
        }
        for st in states:
            if st.get("renderable") is not False:
                continue
            if tuple(st.get("attrs") or []) in grounded_attr_sets:
                resolved_by_twin += 1
                continue
            evidence = st.get("assumption_evidence") or []
            cause = "condition-coupled-default" if evidence else "store-value-unknown"
            sites: list[str] = []
            for pb in st.get("produced_by") or []:
                loc = "{}:{}".format(pb.get("label") or pb.get("file"), pb.get("line"))
                if loc not in sites:
                    sites.append(loc)
            unresolved.append(
                {
                    "composite": idef.get("name"),
                    "attrs": st.get("attrs") or [],
                    "state_tag": st.get("state_tag"),
                    "unresolved_dims": st.get("assumed_dims") or [],
                    "cause": cause,
                    "explanation": _UNRESOLVED_CAUSES[cause],
                    "evidence": [
                        {
                            "selected": e.get("selected"),
                            "ungrounded_dim": e.get("ungrounded_dim"),
                            "missing_condition": e.get("missing_condition"),
                            "declared_default": e.get("default"),
                        }
                        for e in evidence[:8]
                    ],
                    "sites": sites[:12],
                    "playthrough_linked": False,
                }
            )
    for u in unresolved:
        caps = pt_by_tag.get(str(u["composite"])) or []
        if caps:
            u["playthrough_linked"] = True
            u["playthrough_captures"] = len(caps)
            u["playthrough_examples"] = caps[:3]

    # Art gaps: rendered states whose dim value has art elsewhere in the
    # same screen but satisfies no guard that draws it. Aggregated per
    # (tag, art, guard, blocker) so the human sees one row per distinct
    # problem, not one per state.
    art_gaps: list[dict[str, Any]] = []
    art_gap_state_keys: set[tuple[str, str]] = set()
    for idef in shard.image_defs:
        rows = _art_gap_findings(idef)
        if not rows:
            continue
        art_gap_state_keys |= {
            (str(idef.get("name")), str(r.get("state_tag"))) for r in rows
        }
        grouped: dict[tuple, dict[str, Any]] = {}
        for r in rows:
            key = (
                str(r.get("tag")),
                str(r.get("art")),
                str(r.get("guard")),
                tuple(
                    sorted(
                        (b["var"], b["op"], b["value"])
                        for b in r["blocked_by"]
                    )
                ),
                tuple((d["var"], d["value"]) for d in r["value_dims"]),
            )
            g = grouped.get(key)
            if g is None:
                g = {
                    "composite": r.get("composite"),
                    "tag": r.get("tag"),
                    "art": r.get("art"),
                    "guard": r.get("guard"),
                    "value_dims": r.get("value_dims"),
                    "blocked_by": r.get("blocked_by"),
                    "states": 0,
                    "example_state_tags": [],
                    "sites": [],
                    "explanation": _ART_GAP_EXPLANATION,
                }
                grouped[key] = g
            g["states"] += 1
            tag_s = str(r.get("state_tag"))
            if (
                tag_s not in g["example_state_tags"]
                and len(g["example_state_tags"]) < 3
            ):
                g["example_state_tags"].append(tag_s)
            for site in r.get("sites") or []:
                if site not in g["sites"] and len(g["sites"]) < 6:
                    g["sites"].append(site)
        art_gaps.extend(grouped.values())

    screen_errors: list[dict[str, Any]] = []
    for err in shard.errors:
        where = str(err.get("where") or "")
        screen = where.split(":", 1)[1] if ":" in where else where
        text = str(err.get("error") or "")
        diagnosis = _SCREEN_ERROR_DIAGNOSES.get(screen)
        if diagnosis is None:
            err_type = (
                "NameError" if "NameError" in text else "evaluation failure"
            )
            diagnosis = f"Unhandled screen-evaluation failure ({err_type})."
        screen_errors.append(
            {
                "screen": screen,
                "diagnosis": diagnosis,
                "error_tail": text[-1200:],
            }
        )

    missing: list[dict[str, Any]] = []
    skipped_no_layers: list[str] = []
    part_of_skipped: list[dict[str, Any]] = []
    integrity_states: list[dict[str, Any]] = []
    for rec in records:
        for st in rec.get("states") or []:
            status = st.get("status")
            err_text = str(st.get("error") or "")
            state_meta = st.get("state") or {}
            integrity = state_meta.get("integrity") or {}
            standalone = state_meta.get("standalone") or {}
            if (
                integrity.get("status") in ("invalid-unreachable", "invalid-incomplete")
                or standalone.get("status") in ("part-only", "dormant-part", "orphaned-part")
            ):
                integrity_states.append(
                    {
                        "composite": rec.get("name"),
                        "state": st.get("suffix"),
                        "status": (
                            integrity.get("status")
                            if integrity.get("status") in ("invalid-unreachable", "invalid-incomplete")
                            else standalone.get("status")
                        ),
                        "manifest_status": st.get("status") or manifest_status(state_meta),
                        "reason": suppression_reason(state_meta),
                        "evidence": integrity.get("evidence") or {},
                        "standalone": standalone or None,
                        "output_path": st.get("output_path"),
                    }
                )
            if status == "rendered" and (
                st.get("missing_components") or err_text
            ):
                missing.append(
                    {
                        "composite": rec.get("name"),
                        "state": st.get("suffix"),
                        "action": "rendered-without",
                        "detail": st.get("missing_components") or err_text,
                    }
                )
            elif status == "skipped":
                if "missing" in err_text:
                    missing.append(
                        {
                            "composite": rec.get("name"),
                            "state": st.get("suffix"),
                            "action": "skipped-all-components-missing",
                            "detail": err_text,
                        }
                    )
                elif "part of " in err_text:
                    # A part consumed by its parents: NOT "no visible
                    # layers". The parents and the message tell the human
                    # where the art should have come from.
                    part_of_skipped.append(
                        {
                            "composite": rec.get("name"),
                            "parents": (rec.get("metadata") or {}).get("part_of") or [],
                            "detail": err_text,
                        }
                    )
                elif "no visible layers" in err_text:
                    skipped_no_layers.append(str(rec.get("name")))

    return {
        # 2: adds the `art_gaps` section (rendered states whose dim value
        # has art the state cannot show) and its summary counters.
        "schema": 2,
        "hook_version": (shard.meta or {}).get("hook_version"),
        "note": (
            "Human-review list of everything the composite export could not "
            "render, with the diagnosed reason, plus rendered states whose "
            "art is provably absent (art_gaps). Unresolved states are kept "
            "in composites.json but never rendered."
        ),
        "summary": {
            "unresolved_states": len(unresolved),
            "unresolved_composites": len({u["composite"] for u in unresolved}),
            "unresolved_playthrough_linked": sum(
                1 for u in unresolved if u.get("playthrough_linked")
            ),
            "resolved_by_grounded_twin": resolved_by_twin,
            "art_gap_states": len(art_gap_state_keys),
            "art_gap_findings": len(art_gaps),
            "screen_errors": len(screen_errors),
            "missing_component_states": len(missing),
            "skipped_no_visible_layers": len(skipped_no_layers),
            "part_of_skipped": len(part_of_skipped),
            "state_integrity": summarize_records(records),
            "invalid-unreachable": sum(
                1 for row in integrity_states if row["status"] == "invalid-unreachable"
            ),
            "invalid-incomplete": sum(
                1 for row in integrity_states if row["status"] == "invalid-incomplete"
            ),
        },
        "state_integrity": integrity_states,
        "unresolved_states": unresolved,
        "art_gaps": art_gaps,
        "screen_errors": screen_errors,
        "missing_component_states": missing,
        "skipped_no_visible_layers": sorted(set(skipped_no_layers)),
        "part_of_skipped": part_of_skipped,
    }
