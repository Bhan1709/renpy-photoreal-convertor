"""Export-time state integrity and standalone-eligibility policy.

Integrity is deliberately separate from reachability and from asset decoding:
a state can be reachable in the game and still be unsuitable for standalone
export.  The validator runs on worker states before visual dedupe and again
after GUI component stripping.  Invalid states remain in manifests for audit,
but are never eligible for rendering, render-cache reuse, or dedupe canonical
selection.

The named rules below are regression overrides for ambiguous screen/layer
structures in the current staged game.  They are not universal "zero is bad"
heuristics.  In particular, background-only resets and transparent overlays
remain valid.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, Literal

INTEGRITY_VALIDATOR_VERSION = "phase0-integrity-v1"

IntegrityStatus = Literal[
    "valid",
    "game-missing",
    "invalid-unreachable",
    "invalid-incomplete",
    "unsupported",
    "filtered",
]

_INVALID_STATUSES = frozenset({
    "invalid-unreachable",
    "invalid-incomplete",
    "unsupported",
})
_PART_STATUSES = frozenset({"part-only", "dormant-part", "orphaned-part"})


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_zero(value: Any) -> bool:
    return str(value).strip().lower() in {"0", "0.0", "false", "none", ""}


def _is_one(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "1.0", "true"}


def _dimension(values: Mapping[str, Any], *names: str) -> Any | None:
    """Read an exact dimension, tolerating only key-name case differences."""
    lowered = {str(key).lower(): value for key, value in values.items()}
    for name in names:
        if name.lower() in lowered:
            return lowered[name.lower()]
    return None


def _source_sites(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    sites: list[dict[str, Any]] = []
    for site in state.get("produced_by") or ():
        if not isinstance(site, Mapping):
            continue
        row = {
            key: site.get(key)
            for key in ("file", "line", "label")
            if site.get(key) is not None
        }
        if row and row not in sites:
            sites.append(row)
    if not sites and (state.get("file") is not None or state.get("line") is not None):
        row = {
            key: state.get(key)
            for key in ("file", "line", "label")
            if state.get(key) is not None
        }
        if row:
            sites.append(row)
    return sites


def _at_site(state: Mapping[str, Any], name: str, line: int) -> bool:
    expected = name.lower()
    for site in _source_sites(state):
        if _as_int(site.get("line")) != line:
            continue
        label = str(site.get("label") or "").lower()
        source = str(site.get("file") or "").replace("\\", "/").rsplit("/", 1)[-1]
        source = re.sub(r"\.rpym?c?$|\.rpy$", "", source.lower())
        if label == expected or source == expected:
            return True
    return False


def _component_sources(components: Iterable[Any] | None) -> list[str]:
    sources: list[str] = []
    for component in components or ():
        if isinstance(component, Mapping):
            source = component.get("source")
        else:
            source = getattr(component, "source", None)
        if source and str(source) not in sources:
            sources.append(str(source))
    return sources


def _registered_sources(image_def: Mapping[str, Any]) -> list[str]:
    sources = _component_sources(image_def.get("components") or ())
    for source in image_def.get("files") or ():
        if source and str(source) not in sources:
            sources.append(str(source))
    for state in image_def.get("states") or ():
        if not isinstance(state, Mapping):
            continue
        for source in _component_sources(state.get("components") or ()):
            if source not in sources:
                sources.append(source)
    return sources


def _verdict(
    status: IntegrityStatus,
    *,
    reason: str | None = None,
    evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "validator_version": INTEGRITY_VALIDATOR_VERSION,
        "status": status,
    }
    if reason:
        result["reason"] = reason
    if evidence:
        result["evidence"] = dict(evidence)
    return result


def validate_state(
    image_def: Mapping[str, Any],
    state: Mapping[str, Any],
    components: Iterable[Any] | None = None,
) -> dict[str, Any]:
    """Return the integrity verdict for one resolved state.

    The function is pure and performs no filesystem access.  Source evidence
    records registry/resolved paths; actual file existence remains the
    renderer's existing missing-component responsibility.
    """
    name = str(image_def.get("name") or image_def.get("tag") or "")
    values = {
        str(key): value
        for key, value in (state.get("symbolic_overrides") or {}).items()
    }
    selected_sources = _component_sources(
        components if components is not None else state.get("components") or ()
    )

    def evidence(required_groups: list[str]) -> dict[str, Any]:
        return {
            "state_tag": state.get("state_tag"),
            "required_groups": required_groups,
            "actual_dimensions": values,
            "selected_sources": selected_sources,
            "source_sites": _source_sites(state),
            "asset_evidence": {
                "selected_sources": selected_sources,
                "registered_sources": _registered_sources(image_def),
                "note": (
                    "No layer selected is not evidence that the source asset "
                    "is missing. Registered/resolved source paths are retained "
                    "for audit; file existence is checked during render planning."
                ),
            },
        }

    # A visually complete stack can still combine mutually exclusive branches.
    # Keep this narrowly scoped to the evidenced second-meeting site.  A general
    # predecessor-chain/branch-assignment solver belongs to the explorer.
    if name == "giXS1" and _at_site(state, "emGibblySex", 1440):
        outfit = _dimension(values, "giXS1EmmaOutfit")
        player_body = _dimension(values, "giXS1PlayerBody")
        player_cock = _dimension(values, "giXS1PlayerCock", "giXS1Cock")
        frame3 = _dimension(values, "giXS1Frame3")
        if (
            _is_zero(outfit)
            and player_body is not None
            and not _is_zero(player_body)
            and player_cock is not None
            and not _is_zero(player_cock)
            and str(frame3).strip() == "3"
        ):
            return _verdict(
                "invalid-unreachable",
                reason=(
                    "second-meeting emGibblySex:1440 state carries "
                    "PlayerBody/Cock/Frame3 values from the incompatible "
                    "third-meeting branch"
                ),
                evidence=evidence(["second-meeting", "third-meeting"]),
            )

    # Widget-action expansion is a search hint, not execution evidence. A
    # symbolic Toggle/SetVariable path can describe a reachable click without
    # proving that an actual playthrough used it. Only a live playthrough
    # witness makes that visual state eligible for rendering and substitution.
    if (
        state.get("coverage") in ("runtime-resolved", "default-resolved")
        and state.get("grounded_by")
    ):
        return _verdict(
            "unsupported",
            reason=(
                "symbolic widget-action expansion has no playthrough witness; "
                "do not emit a speculative action combination"
            ),
            evidence=evidence(["playthrough-witness-required"]),
        )

    if name == "ghXS1":
        body = _dimension(values, "ghXS1Body")
        head = _dimension(values, "ghXS1Head")
        head_number = _as_int(head)
        if _is_one(body) and head is not None:
            invalid_domain = (
                _is_zero(head) or head_number is None or not 1 <= head_number <= 5
            )
            head_selected = any(
                re.search(r"(?:^|/)head[1-5](?:\.[^./]+)?$", source.replace("\\", "/"))
                for source in selected_sources
            )
            if invalid_domain or not head_selected:
                return _verdict(
                    "invalid-incomplete",
                    reason=(
                        "ghXS1 Body=1 requires one selected Head component "
                        "in the covered 1..5 domain; a zero/out-of-domain value "
                        "or a post-filter stack without that component is incomplete"
                    ),
                    evidence=evidence(["Body", "Head"]),
                )

    if name == "deXS3":
        body = _dimension(values, "deXS1Body")
        if body is not None and not _is_one(body):
            return _verdict(
                "invalid-incomplete",
                reason=(
                    "deXS3 is a standalone scene only while deXS1Body=1; "
                    "deXS1Body=2 belongs to deXS4 and leaves deXS3 as a "
                    "background-only fragment"
                ),
                evidence=evidence(["deXS1Body=1"]),
            )

    if name == "ghXS2":
        body = _dimension(values, "ghXS2Body")
        dependent = {
            key: values[key]
            for key in (
                "ghXS1Head",
                "ghXS2Head",
                "ghXS1Eyes",
                "ghXS2Eyes",
                "ghXS1Brow",
                "ghXS2Brow",
            )
            if key in values and not _is_zero(values[key])
        }
        if _is_zero(body) and dependent:
            return _verdict(
                "invalid-incomplete",
                reason=(
                    "reachable ghXS2 journal fragment selects dependent head/face "
                    "parts without Body; it is incomplete for standalone delivery"
                ),
                evidence=evidence(["Body", *sorted(dependent)]),
            )

    if name == "q1cg3":
        upper = _dimension(values, "q1cg3UpperBody", "q1cg3Torso")
        # The reset branch can leave Torso out of the override map while the
        # resolved stack still selects UpperBody. Source evidence must count;
        # otherwise the real fragment passes as "valid".
        upper_selected = any(
            "upperbody" in source.replace("\\", "/").rsplit("/", 1)[-1].lower()
            for source in selected_sources
        )
        legs = _dimension(values, "q1cg3Legs")
        face_values = [
            _dimension(values, f"q1cg3{group}") for group in ("Eyes", "Mouth", "Brow")
        ]
        if (
            (upper is not None and not _is_zero(upper))
            or upper_selected
        ) and _is_zero(legs) and all(
            value is not None and _is_zero(value) for value in face_values
        ):
            return _verdict(
                "invalid-incomplete",
                reason=(
                    "q1cg3 selects UpperBody without lower-body or face groups; "
                    "the script-faithful reset fragment is not standalone character art"
                ),
                evidence=evidence(["UpperBody", "Legs", "Eyes", "Mouth", "Brow"]),
            )

    return _verdict("valid")


def apply_verdict(state: dict[str, Any], verdict: Mapping[str, Any]) -> None:
    """Attach a verdict and close render eligibility for invalid states."""
    state["integrity"] = dict(verdict)
    if verdict.get("status") in _INVALID_STATUSES:
        state["renderable"] = False


def is_render_eligible(state: Mapping[str, Any]) -> bool:
    """Whether a planned state may enter cache/dedupe/render."""
    if state.get("renderable") is False:
        return False
    integrity = state.get("integrity") or {}
    if integrity.get("status") in _INVALID_STATUSES:
        return False
    standalone = state.get("standalone") or {}
    return standalone.get("status") not in _PART_STATUSES


def manifest_status(state: Mapping[str, Any]) -> str:
    """Manifest status for a state excluded before rendering."""
    integrity = state.get("integrity") or {}
    status = integrity.get("status")
    if status == "invalid-incomplete":
        return "suppressed-incomplete"
    if status == "invalid-unreachable":
        return "suppressed-unreachable"
    standalone = state.get("standalone") or {}
    if standalone.get("status") in _PART_STATUSES:
        return str(standalone["status"])
    return "skipped"


def suppression_reason(state: Mapping[str, Any]) -> str | None:
    integrity = state.get("integrity") or {}
    if integrity.get("status") in _INVALID_STATUSES:
        return str(integrity.get("reason") or integrity["status"])
    standalone = state.get("standalone") or {}
    if standalone.get("status") in _PART_STATUSES:
        return str(standalone.get("reason") or standalone["status"])
    return None


def animation_metadata(image_def: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return explicit temporal metadata, including the riverFX regression override."""
    name = str(image_def.get("name") or image_def.get("tag") or "")
    declared = image_def.get("animation")
    if name != "riverFX" and not isinstance(declared, Mapping):
        return None

    if isinstance(declared, Mapping):
        frames = [str(source) for source in declared.get("frames") or ()]
        duration = declared.get("frame_duration_s", declared.get("frame_duration"))
        repeat = bool(declared.get("repeat"))
        role = str(declared.get("role") or "animation")
        scene_group = [str(item) for item in declared.get("scene_group") or ()]
    else:
        frames = []
        duration = 0.55
        repeat = True
        role = "scene-overlay"
        scene_group = ["bgRiver", "riverFX", "riverWiggleFX", "bgRiverRocky"]

    if name == "riverFX":
        # predict_files() retains all ATL sources even though runtime flattening
        # correctly resolves only the first frame.  Never infer extra frames or
        # fabricate paths when the registry did not provide them.
        discovered: dict[int, str] = {}
        for source in _registered_sources(image_def):
            match = re.search(r"(?:^|/)river([123])(?:\.[^./]+)?$", source.replace("\\", "/"))
            if match:
                discovered.setdefault(int(match.group(1)), source)
        frames = [discovered[index] for index in sorted(discovered)]
        duration = 0.55
        repeat = True
        role = "scene-overlay"
        scene_group = ["bgRiver", "riverFX", "riverWiggleFX", "bgRiverRocky"]

    try:
        duration_value = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        duration_value = None
    return {
        "role": role,
        "frames": frames,
        "frame_duration_s": duration_value,
        "frame_durations_s": [duration_value] * len(frames),
        "repeat": repeat,
        "static_export_policy": "representative-frame",
        "representative_frame": frames[0] if frames else None,
        "full_animation_exported": False,
        "full_static_scene": False,
        "temporal_alternatives_stacked": False,
        "synchronized_timepoints_required": bool(scene_group),
        "scene_group": scene_group,
    }


def representative_components(
    components: list[Any], animation: Mapping[str, Any] | None
) -> list[Any]:
    """Keep one declared frame, never stack temporal alternatives."""
    if not animation:
        return components
    frames = set(animation.get("frames") or ())
    if not frames:
        return components
    representative = animation.get("representative_frame")
    kept = [
        component
        for component in components
        if getattr(component, "source", None) not in frames
        or getattr(component, "source", None) == representative
    ]
    return kept


def standalone_metadata(
    image_def: Mapping[str, Any],
    usages: list[dict[str, Any]],
    part_of: list[str],
    parent_sources: Iterable[str] = (),
    *,
    visual_only: bool = False,
    interactive: bool = False,
) -> dict[str, Any] | None:
    """Classify the two required output-role overrides; retain other behavior."""
    name = str(image_def.get("name") or image_def.get("tag") or "")
    direct = any(usage.get("statement") in ("show", "scene") for usage in usages)
    if name == "giXS1Makeup" and part_of and not direct:
        own_sources = set(_registered_sources(image_def))
        included = bool(own_sources & set(parent_sources))
        status = "part-only" if included else "dormant-part"
        return {
            "status": status,
            "role": "screen-part",
            "standalone": False,
            "nested_only": True,
            "parent_inclusion_verified": included,
            "part_of": list(part_of),
            "reason": (
                "nested makeup sources are included by an eligible parent state"
                if included
                else "nested-only makeup is dormant under current valid parent states; dormancy is not corruption"
            ),
        }
    if part_of and not direct and visual_only and not interactive and name != "riverFX":
        own_sources = set(_registered_sources(image_def))
        included = bool(own_sources & set(parent_sources))
        status = "part-only" if included else "dormant-part"
        return {
            "status": status,
            "role": "screen-part",
            "standalone": False,
            "nested_only": True,
            "parent_inclusion_verified": included,
            "part_of": list(part_of),
            "reason": (
                "nested-only sources are included by an eligible parent state"
                if included
                else "nested-only part is dormant under current valid parent states; do not render as a standalone composite"
            ),
        }
    if name == "riverFX":
        return {
            "status": "valid",
            "role": "scene-overlay",
            "standalone": True,
            "full_static_scene": False,
            "reason": "directly shown transparent animated scene overlay",
        }
    return None


def summarize_records(records: list[dict[str, Any]]) -> dict[str, int]:
    """Census integrity/standalone statuses from manifest records."""
    counts = {
        "valid": 0,
        "game-missing": 0,
        "invalid-unreachable": 0,
        "invalid-incomplete": 0,
        "suppressed-incomplete": 0,
        "part-only": 0,
        "dormant-part": 0,
        "scene-overlay-animation": 0,
    }
    for record in records:
        animation = (record.get("metadata") or {}).get("animation") or {}
        for state in record.get("states") or ():
            metadata = state.get("state") or {}
            integrity = metadata.get("integrity") or {}
            status = str(integrity.get("status") or "valid")
            counts[status] = counts.get(status, 0) + 1
            if state.get("status") == "suppressed-incomplete":
                counts["suppressed-incomplete"] += 1
            standalone = metadata.get("standalone") or {}
            part_status = standalone.get("status")
            if part_status in ("part-only", "dormant-part"):
                counts[part_status] += 1
            if animation and standalone.get("role") == "scene-overlay":
                counts["scene-overlay-animation"] += 1
    return counts


def _normal_source(source: Any) -> str:
    text = str(source or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return re.sub(r"\.rpymc$|\.rpyc$|\.rpy$", "", text)


def _state_matches_usage(state: Mapping[str, Any], usage: Mapping[str, Any]) -> bool:
    usage_line = _as_int(usage.get("line"))
    usage_source = _normal_source(usage.get("source_file"))
    usage_label = str(usage.get("label") or "").lower()
    for site in _source_sites(state):
        if usage_line is not None and _as_int(site.get("line")) != usage_line:
            continue
        site_source = _normal_source(site.get("file"))
        site_label = str(site.get("label") or "").lower()
        if usage_label and site_label:
            if usage_label == site_label:
                return True
        elif usage_source and site_source and usage_source == site_source:
            return True
    return False


def build_usage_substitution_index(
    records: list[dict[str, Any]],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, Any]]:
    """Build the legacy site index plus conservative apply-readiness verdicts.

    A rendered sibling does not automatically make a flagged site ready. The
    current schema-2 index has no dimension-level dispatch proof, so a site
    with an invalid candidate stays blocked until a later applicator supplies
    that mapping. This prevents the giXS1 second-meeting chimera and q1cg3
    reset fragment from borrowing a legitimate sibling's output.
    """
    index: dict[str, list[dict[str, Any]]] = {}
    by_name = {str(record.get("name")): record for record in records}
    report: dict[str, Any] = {
        "apply_ready": True,
        "substitution_status": "ready",
        "covered_usages": 0,
        "blocked_usages": 0,
        "gui_filtered_usages": 0,
        "non_visual_usages": 0,
    }

    for record in records:
        metadata = record.get("metadata") or {}
        states = record.get("states") or []
        rendered = [
            state
            for state in states
            if state.get("status") == "rendered" and state.get("output_path")
        ]
        for usage in record.get("usages") or ():
            key = f"{usage.get('source_file')}:{usage.get('line')}"
            statement = usage.get("statement")
            standalone = metadata.get("standalone") or {}
            animation = metadata.get("animation") or {}
            invalid_matches = [
                state
                for state in states
                if (state.get("state") or {}).get("integrity", {}).get("status")
                in _INVALID_STATUSES
                and _state_matches_usage(state.get("state") or {}, usage)
            ]

            output_path: Any = None
            apply_ready = False
            substitution_status = "blocked-state"
            reason: str | None = None
            if metadata.get("gui_filtered"):
                apply_ready = True
                substitution_status = "gui-filtered"
            elif statement == "hide":
                apply_ready = True
                substitution_status = "non-visual-noop"
            elif animation and not animation.get("full_animation_exported", False):
                substitution_status = "blocked-output"
                reason = "representative static frame is not the complete animation"
            elif standalone.get("standalone") is False:
                if standalone.get("status") == "part-only" and standalone.get(
                    "parent_inclusion_verified"
                ):
                    parents = [
                        by_name.get(str(parent))
                        for parent in metadata.get("part_of") or ()
                    ]
                    parent = next(
                        (
                            candidate
                            for candidate in parents
                            if candidate and candidate.get("output_path")
                        ),
                        None,
                    )
                    if parent is not None:
                        apply_ready = True
                        substitution_status = "nested-parent"
                        output_path = parent.get("output_path")
                if not apply_ready:
                    reason = str(standalone.get("reason") or "nested part has no eligible parent output")
            elif invalid_matches:
                reason = (
                    "site has suppressed invalid state(s); the current index "
                    "has no proven dimension-level substitute"
                )
            elif rendered:
                apply_ready = True
                substitution_status = "covered"
                output_path = rendered[0].get("output_path")
            elif record.get("output_path"):
                # Compatibility for schema-2 records from older callers that
                # predate per-state output entries.
                apply_ready = True
                substitution_status = "covered"
                output_path = record.get("output_path")
            else:
                substitution_status = "blocked-output"
                reason = "no rendered eligible output"

            entry = {
                "name": record.get("name"),
                "tag": record.get("tag"),
                "kind": record.get("kind"),
                "cumulative_attrs": usage.get("cumulative_attrs") or [],
                "output_path": output_path,
                "apply_ready": apply_ready,
                "substitution_status": substitution_status,
            }
            if reason:
                entry["reason"] = reason
            if invalid_matches:
                entry["integrity_verdicts"] = sorted(
                    {
                        str((state.get("state") or {}).get("integrity", {}).get("status"))
                        for state in invalid_matches
                    }
                )
            index.setdefault(key, []).append(entry)
            if substitution_status == "gui-filtered":
                report["gui_filtered_usages"] += 1
            elif substitution_status == "non-visual-noop":
                report["non_visual_usages"] += 1
            elif apply_ready:
                report["covered_usages"] += 1
            else:
                report["blocked_usages"] += 1

    report["apply_ready"] = report["blocked_usages"] == 0
    report["substitution_status"] = "ready" if report["apply_ready"] else "partial"
    return index, report
