"""Export-time state integrity and standalone-eligibility policy.

Integrity is deliberately separate from reachability and from asset decoding:
a state can be reachable in the game and still be unsuitable for standalone
export.  The validator runs on worker states before visual dedupe and again
after GUI component stripping.  Invalid states remain in manifests for audit,
but are never eligible for rendering, render-cache reuse, or dedupe canonical
selection.

Reviewed completeness contracts and branch-contradiction certificates live in
``validation/integrity_rules.json``. The evaluator is declarative and contains
no game-name, asset-name, or source-line branches. Background-only resets and
transparent overlays remain valid; missing values are never inferred merely to
make a contract pass.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

INTEGRITY_VALIDATOR_VERSION = "phase0-integrity-v6"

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


def _component_sources(components: Iterable[Any] | None) -> list[str]:
    # `type(x) is dict` short-circuits before the Mapping ABC check: the
    # validator runs over tens of thousands of plain-JSON components per run,
    # and the ABC machinery dominated its profile (optimization-slice 5
    # pattern). Subclasses still take the isinstance path.
    sources: list[str] = []
    seen: set[str] = set()
    for component in components or ():
        if type(component) is dict or isinstance(component, Mapping):
            source = component.get("source")
        else:
            source = getattr(component, "source", None)
        if source:
            text = str(source)
            if text not in seen:
                seen.add(text)
                sources.append(text)
    return sources


def registered_sources(image_def: Mapping[str, Any]) -> list[str]:
    """Every source the definition (and each of its states) registers.

    validate_state is pure and its callers reuse one definition object
    across many state verdicts, but the old private version re-walked the
    definition's ENTIRE state list for every matched-rule verdict (846k
    component checks / 8.7M Mapping-ABC checks on the production manifest).
    It is now public so batch callers can compute it ONCE per definition and
    pass it to :func:`validate_state` via ``registered_sources=`` — no
    module-level mutable cache (forbidden by the module-state guard).
    """
    sources = _component_sources(image_def.get("components") or ())
    seen = set(sources)
    for source in image_def.get("files") or ():
        if source:
            text = str(source)
            if text not in seen:
                seen.add(text)
                sources.append(text)
    for state in image_def.get("states") or ():
        if type(state) is not dict and not isinstance(state, Mapping):
            continue
        for source in _component_sources(state.get("components") or ()):
            if source not in seen:
                seen.add(source)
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


@lru_cache(maxsize=1)
def _integrity_rules() -> tuple[Mapping[str, Any], ...]:
    """Load and validate the reviewed declarative integrity contracts."""
    path = Path(__file__).with_name("validation") / "integrity_rules.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema") != 1 or not isinstance(payload.get("rules"), list):
        raise ValueError(f"invalid integrity rule pack: {path}")
    rules: list[Mapping[str, Any]] = []
    ids: set[str] = set()
    for rule in payload["rules"]:
        if not isinstance(rule, Mapping):
            raise TypeError("integrity rules must be objects")
        rule_id = str(rule.get("id") or "")
        if not rule_id or rule_id in ids:
            raise ValueError("integrity rule IDs must be non-empty and unique")
        ids.add(rule_id)
        if rule.get("phase", "completeness") not in ("reachability", "completeness"):
            raise ValueError(f"invalid phase for integrity rule {rule_id}")
        verdict = rule.get("verdict") or {}
        if verdict.get("status") not in ("invalid-unreachable", "invalid-incomplete"):
            raise ValueError(f"invalid verdict for integrity rule {rule_id}")
        for predicate in _rule_predicates(rule):
            if predicate.get("source"):
                re.compile(str(predicate["source"]))
        rules.append(rule)
    return tuple(rules)


def _rule_predicates(rule: Mapping[str, Any]) -> Iterable[Mapping[str, Any]]:
    for group_name in ("all", "any"):
        for predicate in rule.get(group_name) or ():
            if not isinstance(predicate, Mapping):
                raise TypeError("integrity predicates must be objects")
            nested = predicate.get("any") or predicate.get("all")
            if nested:
                for child in nested:
                    if not isinstance(child, Mapping):
                        raise TypeError("nested integrity predicates must be objects")
                    yield child
            else:
                yield predicate


def _rule_matches(
    rule: Mapping[str, Any], name: str, state: Mapping[str, Any]
) -> bool:
    match = rule.get("match") or {}
    if str(match.get("name") or "") != name:
        return False
    site = match.get("site") or {}
    if not site:
        return True
    line = _as_int(site.get("line"))
    lines = {_as_int(value) for value in site.get("lines") or ()}
    for source_site in _source_sites(state):
        if line is not None and _as_int(source_site.get("line")) != line:
            continue
        if lines and _as_int(source_site.get("line")) not in lines:
            continue
        label = str(site.get("label") or "").lower()
        source = str(site.get("file") or "").lower()
        site_label = str(source_site.get("label") or "").lower()
        site_file = str(source_site.get("file") or "").replace("\\", "/").rsplit("/", 1)[-1]
        site_file = re.sub(r"\.rpymc$|\.rpyc$|\.rpy$", "", site_file.lower())
        if label and label != site_label:
            continue
        if source and source != site_file:
            continue
        return True
    return False


@lru_cache(maxsize=256)
def _predicate_pattern(source: str, flags: int) -> re.Pattern[str]:
    # Rule predicates are fixed strings evaluated per state per source;
    # compiling once removes the per-call re.parse cost.
    return re.compile(source, flags)


def _predicate_matches(
    predicate: Mapping[str, Any],
    values: Mapping[str, Any],
    selected_sources: list[str],
) -> bool:
    nested_any = predicate.get("any")
    if nested_any:
        return any(
            _predicate_matches(child, values, selected_sources)
            for child in nested_any
        )
    nested_all = predicate.get("all")
    if nested_all:
        return all(
            _predicate_matches(child, values, selected_sources)
            for child in nested_all
        )
    if "source" in predicate:
        source_texts = selected_sources
        if predicate.get("basename"):
            source_texts = [source.replace("\\", "/").rsplit("/", 1)[-1] for source in source_texts]
        flags = re.IGNORECASE if predicate.get("ignore_case") else 0
        pattern = _predicate_pattern(str(predicate["source"]), flags)
        found = any(
            pattern.search(source) is not None
            for source in source_texts
        )
        return found is bool(predicate.get("present", True))

    dimensions = predicate.get("dimension") or ()
    if isinstance(dimensions, str):
        dimensions = (dimensions,)
    value = _dimension(values, *(str(name) for name in dimensions))
    operation = str(predicate.get("op") or "present")
    if operation == "present":
        return value is not None
    if operation == "zero":
        return _is_zero(value)
    if operation == "present_zero":
        return value is not None and _is_zero(value)
    if operation == "nonzero":
        return value is not None and not _is_zero(value)
    if operation == "one":
        return _is_one(value)
    if operation == "not_one":
        return value is not None and not _is_one(value)
    if operation == "equals":
        return str(value).strip() == str(predicate.get("value"))
    if operation == "invalid_int_domain":
        number = _as_int(value)
        minimum = _as_int(predicate.get("minimum"))
        maximum = _as_int(predicate.get("maximum"))
        return (
            _is_zero(value)
            or number is None
            or (minimum is not None and number < minimum)
            or (maximum is not None and number > maximum)
        )
    raise ValueError(f"unknown integrity predicate operation: {operation}")


def _declarative_verdict(
    phase: str,
    *,
    image_def: Mapping[str, Any],
    state: Mapping[str, Any],
    values: Mapping[str, Any],
    selected_sources: list[str],
    evidence: Any,
) -> dict[str, Any] | None:
    name = str(image_def.get("name") or image_def.get("tag") or "")
    for rule in _integrity_rules():
        if rule.get("phase", "completeness") != phase or not _rule_matches(rule, name, state):
            continue
        required = rule.get("all") or ()
        alternatives = rule.get("any") or ()
        if not all(
            _predicate_matches(predicate, values, selected_sources)
            for predicate in required
        ):
            continue
        if alternatives and not any(
            _predicate_matches(predicate, values, selected_sources)
            for predicate in alternatives
        ):
            continue
        verdict = rule["verdict"]
        proof = evidence([str(group) for group in verdict.get("required_groups") or ()])
        proof["rule_id"] = str(rule["id"])
        if rule.get("certificate"):
            proof["certificate"] = dict(rule["certificate"])
        return _verdict(
            verdict["status"],
            reason=str(verdict.get("reason") or rule["id"]),
            evidence=proof,
        )
    return None


def validate_state(
    image_def: Mapping[str, Any],
    state: Mapping[str, Any],
    components: Iterable[Any] | None = None,
    *,
    registered_sources_list: list[str] | None = None,
) -> dict[str, Any]:
    """Return the integrity verdict for one resolved state.

    The function is pure and performs no filesystem access.  Source evidence
    records registry/resolved paths; actual file existence remains the
    renderer's existing missing-component responsibility.

    ``registered_sources_list`` lets batch callers supply the definition's
    precomputed :func:`registered_sources` (they usually validate many states
    of one definition); without it the definition is walked per verdict as
    before.
    """
    values = {
        str(key): value
        for key, value in (state.get("symbolic_overrides") or {}).items()
    }
    selected_sources = _component_sources(
        components if components is not None else state.get("components") or ()
    )
    definition_sources = (
        registered_sources_list
        if registered_sources_list is not None
        else registered_sources(image_def)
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
                # Copy: callers may pass a shared per-definition list, and
                # verdict payloads must never alias caller state.
                "registered_sources": list(definition_sources),
                "note": (
                    "No layer selected is not evidence that the source asset "
                    "is missing. Registered/resolved source paths are retained "
                    "for audit; file existence is checked during render planning."
                ),
            },
        }

    reachability_verdict = _declarative_verdict(
        "reachability",
        image_def=image_def,
        state=state,
        values=values,
        selected_sources=selected_sources,
        evidence=evidence,
    )
    if reachability_verdict is not None:
        return reachability_verdict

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

    unsupported_reason = state.get("unsupported_reason")
    if unsupported_reason:
        return _verdict(
            "unsupported",
            reason=str(unsupported_reason),
            evidence=evidence(["runtime-resolved-conditions-required"]),
        )

    completeness_verdict = _declarative_verdict(
        "completeness",
        image_def=image_def,
        state=state,
        values=values,
        selected_sources=selected_sources,
        evidence=evidence,
    )
    if completeness_verdict is not None:
        return completeness_verdict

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
    """Return temporal metadata declared by runtime ATL or live witnesses."""
    declared = image_def.get("animation")
    if not isinstance(declared, Mapping):
        return None

    frames = [str(source) for source in declared.get("frames") or ()]
    duration = declared.get("frame_duration_s", declared.get("frame_duration"))
    repeat = bool(declared.get("repeat"))
    role = str(declared.get("role") or "animation")
    scene_group = [str(item) for item in declared.get("scene_group") or ()]
    representative = declared.get("representative_frame")
    representative_sources = [
        str(source)
        for source in declared.get("representative_sources") or ()
    ]
    if not representative_sources and representative:
        representative_sources = [str(representative)]
    if not representative_sources and frames:
        representative_sources = [frames[0]]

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
        "representative_frame": (
            str(representative)
            if representative
            else representative_sources[0]
            if representative_sources
            else None
        ),
        "representative_sources": representative_sources,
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
    representative_sources = set(
        animation.get("representative_sources")
        or (
            [animation["representative_frame"]]
            if animation.get("representative_frame")
            else []
        )
    )
    kept = [
        component
        for component in components
        if getattr(component, "source", None) not in frames
        or getattr(component, "source", None) in representative_sources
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
    direct = any(usage.get("statement") in ("show", "scene") for usage in usages)
    if part_of and not direct and visual_only and not interactive:
        own_sources = set(registered_sources(image_def))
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
    animation = animation_metadata(image_def)
    if animation and direct:
        return {
            "status": "valid",
            "role": str(animation.get("role") or "animation"),
            "standalone": True,
            "full_static_scene": False,
            "reason": "directly shown native animation; static output is representative only",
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
        # The invalid-status filter is usage-independent — hoist it out of the
        # per-usage loop so only `_state_matches_usage` runs per usage over
        # the (usually few) invalid states.
        invalid_state_metas = [
            state.get("state") or {}
            for state in states
            if (state.get("state") or {}).get("integrity", {}).get("status")
            in _INVALID_STATUSES
        ]
        for usage in record.get("usages") or ():
            key = f"{usage.get('source_file')}:{usage.get('line')}"
            statement = usage.get("statement")
            standalone = metadata.get("standalone") or {}
            animation = metadata.get("animation") or {}
            invalid_matches = [
                state_meta
                for state_meta in invalid_state_metas
                if _state_matches_usage(state_meta, usage)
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
                        str(state_meta.get("integrity", {}).get("status"))
                        for state_meta in invalid_matches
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
