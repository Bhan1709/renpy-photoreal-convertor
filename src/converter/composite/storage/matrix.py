"""Build and query the public SQLite substitution matrix.

A rendered sibling never proves coverage: when a site's own state is invalid,
only a valid rendered state with matching source-site evidence can cover it.
This is the storage equivalent of the regression checks in integrity.py.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from typing import Any

from ..gui_filter import is_gui_asset
from ..renderer import _is_image_file, resolve_component_path
from .db import canonical_json, transaction
from .evidence import execution_witness_aliases
from .manifest import validate_run_integrity

_ACCEPTED_USAGE_STATUSES = frozenset(
    {
        "covered",
        "definition-dispatch",
        "direct-file",
        "game-missing",
        "nested-parent",
        "non-visual-noop",
        "gui-filtered",
    }
)


@dataclass(frozen=True)
class SubstitutionResult:
    apply_ready: bool
    covered_usages: int
    blocked_usages: int
    gui_filtered_usages: int
    non_visual_usages: int


def _normal_source(source: Any) -> str:
    text = str(source or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return re.sub(r"\.rpymc$|\.rpyc$|\.rpy$", "", text)


def _state_sites(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    sites: list[dict[str, Any]] = []
    for site in metadata.get("produced_by") or ():
        if not isinstance(site, dict):
            continue
        row = {
            key: site.get(key)
            for key in ("file", "line", "label")
            if site.get(key) is not None
        }
        if row and row not in sites:
            sites.append(row)
    if not sites and (metadata.get("file") is not None or metadata.get("line") is not None):
        sites.append(
            {
                key: metadata.get(key)
                for key in ("file", "line", "label")
                if metadata.get(key) is not None
            }
        )
    return sites


def _match_sites(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    """Precompute normalized provenance once per state, never per usage."""
    sites: list[dict[str, Any]] = []
    for site in _state_sites(metadata):
        try:
            line = int(site.get("line") or -1)
        except (TypeError, ValueError):
            line = -1
        sites.append(
            {
                "line": line,
                "label": str(site.get("label") or "").lower(),
                "source": _normal_source(site.get("file")),
            }
        )
    return sites


def _is_nonvisual_usage(usage: sqlite3.Row, definition: dict[str, Any]) -> bool:
    """Hide/show-layer, native text, and attribute-free Say need no composite.

    Say-with-attributes is a visual mutation like `show`; plain dialogue is
    not, even when its speaker has an image tag.
    """
    definition_row = definition.get("row")
    if definition_row is not None and definition_row["kind"] == "displayable" and definition_row["name"] in ("text", "vtext"):
        return True
    if usage["statement"] in ("hide", "show_layer"):
        return True
    if usage["statement"] == "say":
        try:
            return not bool(json.loads(usage["attributes_json"] or "[]"))
        except json.JSONDecodeError:
            return True
    return False


def _is_empty_nonvisual_definition(
    usage: sqlite3.Row,
    definition: dict[str, Any],
) -> bool:
    """Empty definitions and native text/button-only screens need no composite."""
    if usage["statement"] not in ("show", "scene", "show_screen"):
        return False
    row = definition.get("row")
    metadata = definition.get("metadata") or {}
    if row is None or metadata.get("renderable") is not False:
        return False
    gui = metadata.get("gui") or {}
    if gui.get("total_assets") not in (None, 0):
        return False
    if (
        metadata.get("uses_images")
        or metadata.get("uses_images_static")
        or metadata.get("art_guards")
        or metadata.get("control_assets")
    ):
        return False
    for state in definition.get("states") or []:
        try:
            components = json.loads(state["row"]["components_json"] or "[]")
        except json.JSONDecodeError:
            return False
        if any(component.get("source") for component in components if isinstance(component, dict)):
            return False
    return True


def _is_gui_stripped_only(
    definition: dict[str, Any],
    definitions: dict[str, dict[str, Any]],
    *,
    allow_direct_art_guards: bool = False,
    definition_names: dict[str, dict[str, Any]] | None = None,
) -> bool:
    """All visual states were stripped by the declared GUI component filter."""
    saw_component = False
    saw_gui_strip = False
    metadata = definition.get("metadata") or {}
    gui = metadata.get("gui") or {}
    all_gui_evidence = (
        str(gui.get("reason") or "").startswith("all resolved components are GUI art")
        or bool(metadata.get("gui_components_stripped"))
        or bool(metadata.get("control_assets"))
    )
    for source in metadata.get("control_assets") or []:
        saw_component = True
        if not is_gui_asset(str(source)):
            return False
    for guard in metadata.get("art_guards") or []:
        source = str(guard.get("file") or "")
        if ("/" in source or "." in source) and not is_gui_asset(source) and not allow_direct_art_guards:
            return False
    for state in definition.get("states") or []:
        row = state["row"]
        try:
            components = json.loads(row["components_json"] or "[]")
        except json.JSONDecodeError:
            return False
        for component in components:
            if not isinstance(component, dict) or not component.get("source"):
                continue
            saw_component = True
            source = str(component["source"])
            if definition_names is not None:
                nested = definition_names.get(source)
            else:
                nested = next(
                    (
                        candidate
                        for candidate in definitions.values()
                        if candidate["row"]["name"] == source
                    ),
                    None,
                )
            nested_metadata = (nested or {}).get("metadata") or {}
            nested_gui = nested_metadata.get("gui") or {}
            if nested and (nested_metadata.get("gui_filtered") or nested_gui.get("filtered")):
                continue
            if not is_gui_asset(source):
                return False
        error = str(row["error"] or "")
        if error.startswith("every component is a gui/ asset"):
            saw_gui_strip = True
    return saw_component and (saw_gui_strip or all_gui_evidence)


def _all_states_valid(definition: dict[str, Any]) -> bool:
    states = definition.get("states") or []
    return bool(states) and all(
        state["row"]["integrity"] in ("valid", "game-missing") for state in states
    )


def _direct_art_guard_result(
    definition: dict[str, Any],
    definitions: dict[str, dict[str, Any]],
    game_folder: Any,
) -> tuple[str, str, str | None, str | None] | None:
    if game_folder is None or not _all_states_valid(definition):
        return None
    if not _is_gui_stripped_only(
        definition,
        definitions,
        allow_direct_art_guards=True,
    ):
        return None
    metadata = definition.get("metadata") or {}
    paths = [
        str(guard.get("file") or "")
        for guard in metadata.get("art_guards") or []
        if guard.get("file") and not is_gui_asset(str(guard.get("file")))
    ]
    if not paths:
        return None
    resolved = resolve_component_path(paths[0], game_folder)
    if resolved is None:
        return "blocked-asset", "blocked-asset", None, f"direct art-guard asset not found: {paths[0]}"
    return "direct-file", "screen-wrapper", str(resolved), None


def _direct_component_result(
    definition: dict[str, Any],
    game_folder: Any,
) -> tuple[str, str, str | None, str | None] | None:
    """One valid state built from one direct file needs no generated composite."""
    if game_folder is None or not _all_states_valid(definition):
        return None
    states = definition.get("states") or []
    if len(states) != 1:
        return None
    try:
        components = json.loads(states[0]["row"]["components_json"] or "[]")
    except json.JSONDecodeError:
        return None
    if len(components) != 1:
        return None
    source = str(components[0].get("source") or "")
    if not source or is_gui_asset(source) or not _is_image_file(source):
        return None
    resolved = resolve_component_path(source, game_folder)
    if resolved is None:
        return "blocked-asset", "blocked-asset", None, f"direct component not found: {source}"
    return "direct-file", "site-image", str(resolved), None


def _native_animation_result(
    definition: dict[str, Any],
    game_folder: Any,
) -> tuple[str, str, str | None, str | None] | None:
    """Retain a native scene-overlay animation instead of flattening it."""
    metadata = definition.get("metadata") or {}
    animation = metadata.get("animation") or {}
    standalone = metadata.get("standalone") or {}
    if (
        not animation
        or animation.get("full_animation_exported", False)
        or animation.get("full_static_scene") is not False
        or standalone.get("standalone") is not True
        or standalone.get("role") != "scene-overlay"
        or game_folder is None
    ):
        return None
    for frame in animation.get("frames") or []:
        if resolve_component_path(str(frame), game_folder) is None:
            return "blocked-asset", "blocked-asset", None, f"animation frame not found: {frame}"
    representative = str(animation.get("representative_frame") or "")
    resolved = resolve_component_path(representative, game_folder) if representative else None
    if resolved is None:
        return "blocked-asset", "blocked-asset", None, "animation representative frame not found"
    return (
        "direct-file",
        "scene-group",
        str(resolved),
        "native animated overlay retained; representative frame is provenance only",
    )


def _native_incomplete_scene_result(
    definition: dict[str, Any],
    game_folder: Any,
) -> tuple[str, str, str | None, str | None] | None:
    """Retain an original scene when its standalone composite is incomplete."""
    if game_folder is None:
        return None
    states = definition.get("states") or []
    if not any(
        state["row"]["integrity"] == "invalid-incomplete" for state in states
    ):
        return None
    for state in states:
        try:
            components = json.loads(state["row"]["components_json"] or "[]")
        except json.JSONDecodeError:
            continue
        for component in components:
            if not isinstance(component, dict):
                continue
            source = str(component.get("source") or "")
            if not _is_image_file(source):
                continue
            resolved = resolve_component_path(source, game_folder)
            if resolved is not None:
                return (
                    "direct-file",
                    "scene-group",
                    str(resolved),
                    "native scene retained because the standalone composite is incomplete",
                )
    return None


def _direct_asset_result(
    usage: sqlite3.Row,
    game_folder: Any,
) -> tuple[str, str, str | None, str | None] | None:
    """Resolve a direct image filename usage without a registry definition."""
    raw = str(usage["raw_name"] or "").strip().strip("\"'")
    if not raw or not _is_image_file(raw):
        return None
    if is_gui_asset(raw):
        return "gui-filtered", "gui-filtered", None, "gui asset filtered by policy"
    if game_folder is None:
        return None
    resolved = resolve_component_path(raw, game_folder)
    if resolved is None:
        return "blocked-asset", "blocked-asset", None, f"direct asset not found: {raw}"
    return "direct-file", "site-image", str(resolved), None


def _matches_usage(
    state: dict[str, Any],
    usage: sqlite3.Row,
    usage_source: str | None = None,
    usage_label: str | None = None,
) -> bool:
    if usage_source is None:
        usage_source = _normal_source(usage["source_file"])
    if usage_label is None:
        usage_label = str(usage["label"] or "").lower()
    for site in state["_match_sites"]:
        if site["line"] != usage["source_line"]:
            continue
        site_label = site["label"]
        if usage_label and site_label:
            if usage_label == site_label:
                return True
        elif usage_source == site["source"]:
            return True
    return False


def _load_definitions(conn: sqlite3.Connection, run_id: str) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM definitions WHERE run_id = ?", (run_id,)
    ).fetchall()
    definitions: dict[str, dict[str, Any]] = {}
    for row in rows:
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            metadata = {}
        definitions[str(row["definition_id"])] = {"row": row, "metadata": metadata, "states": []}
    return definitions


def output_aliases(conn: sqlite3.Connection, definition_id: str) -> dict[str, tuple[str, str]]:
    """Map valid output-less states to an exact-visual rendered alias.

    Aliases are permitted only inside one definition and one visual key. The
    target must itself have passed integrity and have a rendered/cached output.
    """
    rows = conn.execute(
        """
        SELECT state_id, visual_key, status, integrity, output_path
        FROM states WHERE definition_id = ?
        """,
        (definition_id,),
    ).fetchall()
    targets: dict[str, tuple[str, str]] = {}
    for row in rows:
        if (
            row["output_path"]
            and row["status"] in ("rendered", "cached")
            and row["integrity"] in ("valid", "game-missing")
        ):
            targets.setdefault(str(row["visual_key"]), (str(row["output_path"]), str(row["state_id"])))
    aliases: dict[str, tuple[str, str]] = {}
    for row in rows:
        if row["output_path"] or row["integrity"] not in ("valid", "game-missing", "unresolved"):
            continue
        target = targets.get(str(row["visual_key"]))
        if target is not None:
            aliases[str(row["state_id"])] = target
    for state_id, target in execution_witness_aliases(conn, definition_id).items():
        aliases.setdefault(state_id, target)
    return aliases


def _load_states(conn: sqlite3.Connection, run_id: str) -> dict[str, list[dict[str, Any]]]:
    by_definition: dict[str, list[dict[str, Any]]] = {}
    rows = conn.execute(
        """
        SELECT s.* FROM states s JOIN definitions d ON d.definition_id = s.definition_id
        WHERE d.run_id = ? ORDER BY s.definition_id, s.state_key
        """,
        (run_id,),
    ).fetchall()
    aliases_by_definition: dict[str, dict[str, tuple[str, str]]] = {}
    for row in rows:
        definition_id = str(row["definition_id"])
        state_id = str(row["state_id"])
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            metadata = {}
        row_data = dict(row)
        aliases = aliases_by_definition.setdefault(
            definition_id, output_aliases(conn, definition_id)
        )
        alias = aliases.get(state_id)
        if alias is not None:
            row_data["output_path"], target_id = alias
            row_data["status"] = "rendered"
            metadata["output_alias_state_id"] = target_id
        by_definition.setdefault(definition_id, []).append(
            {
                "row": row_data,
                "metadata": metadata,
                "_match_sites": _match_sites(metadata),
            }
        )
    return by_definition


def _state_site_keys(state: dict[str, Any]) -> set[tuple[str, int]]:
    metadata = state.get("metadata") or {}
    sites: set[tuple[str, int]] = set()
    for provenance in metadata.get("produced_by") or []:
        if not isinstance(provenance, dict):
            continue
        source = provenance.get("file") or provenance.get("source_file")
        line = provenance.get("line")
        if source and isinstance(line, int):
            sites.add((str(source), line))
    source = metadata.get("file")
    line = metadata.get("line")
    if source and isinstance(line, int):
        sites.add((str(source), line))
    return sites


def _dispatch_ineligibility(
    state_rows: list[dict[str, Any]],
    usage: sqlite3.Row | None = None,
    *,
    partial_dimensions: bool = False,
) -> str | None:
    """Return why the discovered states cannot form an exact dispatch."""
    if not state_rows:
        return "no discovered states"
    prepared: list[
        tuple[dict[str, Any], dict[str, Any], tuple[str, ...], dict[str, Any]]
    ] = []
    for state in state_rows:
        row = state["row"]
        try:
            components = json.loads(row["components_json"] or "[]")
        except json.JSONDecodeError:
            components = None
        if (
            components == []
            and row["integrity"] in ("valid", "game-missing")
            and not row["output_path"]
        ):
            # GUI stripping can leave a valid zero-state alongside a real
            # playthrough-rendered state. It is a nonvisual no-op, not a
            # missing output that should veto the whole definition dispatch.
            continue
        if (
            row["status"] not in ("rendered", "cached")
            or row["integrity"] not in ("valid", "game-missing")
            or not row["output_path"]
        ):
            return f"state {row['state_id']} has no valid rendered dispatch output"
        try:
            raw_attributes = json.loads(row["attrs_json"] or "[]")
        except json.JSONDecodeError:
            return f"state {row['state_id']} has invalid attribute metadata"
        if not isinstance(raw_attributes, list):
            return f"state {row['state_id']} has non-list attribute metadata"
        attributes = tuple(sorted({str(value) for value in raw_attributes}))
        overrides = state["metadata"].get("symbolic_overrides") or {}
        if not isinstance(overrides, dict):
            return f"state {row['state_id']} has invalid symbolic dimensions"
        prepared.append((state, row, attributes, overrides))

    if (
        usage is not None
        and usage["layer"] not in (None, "master")
        and any(attributes for _, _, attributes, _ in prepared)
    ):
        return "attribute dispatch on an explicit non-master layer is unsupported"

    if all(not overrides for _, _, _, overrides in prepared):
        seen_attributes: dict[tuple[str, ...], str] = {}
        for _, row, attributes, _ in prepared:
            visual_key = str(row["visual_key"])
            if attributes in seen_attributes:
                if seen_attributes[attributes] != visual_key:
                    return f"state {row['state_id']} duplicates a static attribute outcome"
                continue
            seen_attributes[attributes] = visual_key
        return None

    dimensions: dict[tuple[str, ...], frozenset[str]] = {}
    seen: dict[tuple[tuple[str, ...], tuple[tuple[str, str], ...]], tuple[str, dict[str, Any]]] = {}
    for state, row, attributes, overrides in prepared:
        keys = frozenset(str(key) for key in overrides)
        if partial_dimensions and not keys:
            return f"state {row['state_id']} has no symbolic dispatch dimensions"
        if not partial_dimensions and attributes in dimensions and keys != dimensions[attributes]:
            return "dispatch states use inconsistent symbolic dimensions"
        dimensions[attributes] = keys
        identity = tuple(sorted((str(key), str(value)) for key, value in overrides.items()))
        key = (attributes, identity)
        visual_key = str(row["visual_key"])
        if key in seen:
            previous_visual, previous_state = seen[key]
            if previous_visual != visual_key:
                previous_sites = _state_site_keys(previous_state)
                current_sites = _state_site_keys(state)
                if previous_sites and current_sites and not (
                    previous_sites & current_sites
                ):
                    # Different source sites may show the same character at
                    # different placements. Those are distinct scenes, not a
                    # duplicate condition within one visual outcome.
                    continue
                return f"state {row['state_id']} duplicates another dispatch condition"
            continue
        seen[key] = (visual_key, state)
    return None


def refresh_substitution_matrix(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    game_folder: Any = None,
) -> SubstitutionResult:
    """Refresh every usage mapping and return the apply-readiness census.

    ``game_folder`` enables direct file-backed usages. It is optional so host
    tests and normalized shards can remain independent of a staged game tree.
    """
    validate_run_integrity(conn, run_id)
    definitions = _load_definitions(conn, run_id)
    states = _load_states(conn, run_id)
    for definition_id, definition in definitions.items():
        definition["states"] = states.get(definition_id, [])
    usages = conn.execute(
        """
        SELECT u.*, s.source_file, s.source_line, s.label, s.statement
        FROM definition_usages u JOIN sites s ON s.site_id = u.site_id
        WHERE u.run_id = ? ORDER BY s.source_file, s.source_line, u.usage_id
        """,
        (run_id,),
    ).fetchall()
    covered = blocked = gui_filtered = non_visual = 0
    animation_cache: dict[str, tuple[str, str, str | None, str | None] | None] = {}
    component_cache: dict[str, tuple[str, str, str | None, str | None] | None] = {}
    guard_cache: dict[str, tuple[str, str, str | None, str | None] | None] = {}
    dispatch_cache: dict[tuple[str, bool, str | None], str | None] = {}

    def dispatch_reason(
        definition_id: str,
        state_rows: list[dict[str, Any]],
        usage: sqlite3.Row,
        *,
        partial_dimensions: bool = False,
    ) -> str | None:
        key = (definition_id, partial_dimensions, usage["layer"])
        if key not in dispatch_cache:
            dispatch_cache[key] = _dispatch_ineligibility(
                state_rows,
                usage,
                partial_dimensions=partial_dimensions,
            )
        return dispatch_cache[key]

    with transaction(conn):
        for usage in usages:
            definition_id = usage["definition_id"]
            definition = definitions.get(definition_id) or {"metadata": {}, "states": []}
            metadata = definition["metadata"]
            state_rows = definition["states"]
            usage_source = _normal_source(usage["source_file"])
            usage_label = str(usage["label"] or "").lower()
            invalid_matches = [
                state
                for state in state_rows
                if state["row"]["integrity"] in ("invalid-incomplete", "invalid-unreachable")
                and _matches_usage(state, usage, usage_source, usage_label)
            ]
            rendered = [
                state
                for state in state_rows
                if state["row"]["status"] in ("rendered", "cached")
                and state["row"]["output_path"]
                and state["row"]["integrity"] in ("valid", "game-missing")
            ]
            same_site_rendered = [
                state for state in rendered if _matches_usage(state, usage, usage_source, usage_label)
            ]
            unknown_matches = [
                state
                for state in state_rows
                if state["row"]["integrity"] == "unknown"
                and _matches_usage(state, usage, usage_source, usage_label)
            ]
            standalone = (metadata.get("standalone") or {})
            animation = metadata.get("animation") or {}
            output_path = None
            state_id = None
            reason: str | None = None
            direct_cache_key = str(definition_id or usage["usage_id"])
            unreachable_matches = [
                state
                for state in state_rows
                if state["row"]["integrity"] == "invalid-unreachable"
                and _matches_usage(state, usage, usage_source, usage_label)
            ]
            incomplete_matches = [
                state for state in invalid_matches if state["row"]["integrity"] != "invalid-unreachable"
            ]
            if unreachable_matches and not incomplete_matches:
                status = "non-visual-noop"
                strategy = "non-visual-noop"
                reason = "explicitly unreachable branch needs no substitution"
                non_visual += 1
            elif metadata.get("gui_filtered"):
                status = "gui-filtered"
                strategy = "gui-filtered"
                gui_filtered += 1
            elif _is_empty_nonvisual_definition(usage, definition) or _is_nonvisual_usage(usage, definition):
                status = "non-visual-noop"
                strategy = "non-visual-noop"
                non_visual += 1
            elif animation and not animation.get("full_animation_exported", False):
                if direct_cache_key not in animation_cache:
                    animation_cache[direct_cache_key] = _native_animation_result(definition, game_folder)
                native_animation = animation_cache[direct_cache_key]
                if native_animation is not None:
                    status, strategy, output_path, reason = native_animation
                else:
                    status = "blocked-output"
                    strategy = "blocked-output"
                    reason = "representative static frame is not the complete animation"
            elif standalone.get("standalone") is False:
                status = "blocked-output"
                strategy = "nested-parent"
                reason = str(standalone.get("reason") or "nested part has no eligible parent output")
                if standalone.get("status") == "part-only" and standalone.get(
                    "parent_inclusion_verified"
                ):
                    parents = [
                        by_name["row"]["name"]
                        for by_name in definitions.values()
                        if by_name["row"]["name"] in (metadata.get("part_of") or ())
                    ]
                    if parents:
                        # A parent was verified by structural inclusion. Its own
                        # first valid output is a valid alias target, never a
                        # different site's character state.
                        for parent in parents:
                            parent_rendered = [
                                state
                                for state in parent["states"]
                                if state["row"]["status"] in ("rendered", "cached")
                                and state["row"]["output_path"]
                            ]
                            if parent_rendered:
                                status = "nested-parent"
                                output_path = parent_rendered[0]["row"]["output_path"]
                                state_id = parent_rendered[0]["row"]["state_id"]
                                reason = None
                                break
            elif invalid_matches:
                if same_site_rendered and usage["statement"] != "show_screen":
                    chosen = same_site_rendered[0]
                    output_path = chosen["row"]["output_path"]
                    state_id = chosen["row"]["state_id"]
                    status = "covered"
                    strategy = "site-image"
                else:
                    native_scene = _native_incomplete_scene_result(definition, game_folder)
                    if native_scene is not None:
                        status, strategy, output_path, reason = native_scene
                    else:
                        status = "blocked-state"
                        strategy = "blocked-state"
                        reason = (
                            "screen has suppressed invalid state(s); a partial background dispatch is forbidden"
                            if usage["statement"] == "show_screen"
                            else "site has suppressed invalid state(s) and no valid same-site output"
                        )
            elif unknown_matches:
                status = "blocked-integrity"
                strategy = "blocked-integrity"
                reason = "state has not passed the integrity validator"
            elif usage["statement"] == "say" and rendered:
                # Say-with-attributes reaches renpy.show() inside Character.
                # Keep the dialogue node intact and replace the complete image
                # definition, not the speaker/text/interaction statement.
                dispatch_ineligibility = dispatch_reason(str(definition_id or usage["usage_id"]), state_rows, usage)
                if dispatch_ineligibility:
                    native_scene = _native_incomplete_scene_result(definition, game_folder)
                    if native_scene is not None:
                        status, strategy, output_path, reason = native_scene
                    else:
                        status = "blocked-output"
                        strategy = "blocked-output"
                        reason = dispatch_ineligibility
                else:
                    chosen = rendered[0]
                    output_path = chosen["row"]["output_path"]
                    state_id = chosen["row"]["state_id"]
                    status = "definition-dispatch"
                    strategy = "definition-dispatch"
                    reason = "use the complete definition dispatch for say-with-attributes"
            elif usage["statement"] == "show_screen" and rendered:
                # A screen definition is shared by its call/show sites. One
                # same-site image cannot cover a multi-state screen; retain the
                # interactions and dispatch the complete background instead.
                dispatch_ineligibility = dispatch_reason(
                    str(definition_id or usage["usage_id"]),
                    state_rows,
                    usage,
                    partial_dimensions=True,
                )
                static = len(state_rows) == 1
                if dispatch_ineligibility and not static:
                    native_scene = _native_incomplete_scene_result(definition, game_folder)
                    if native_scene is not None:
                        status, strategy, output_path, reason = native_scene
                    else:
                        status = "blocked-output"
                        strategy = "blocked-output"
                        reason = dispatch_ineligibility
                else:
                    chosen = rendered[0]
                    output_path = chosen["row"]["output_path"]
                    state_id = chosen["row"]["state_id"]
                    strategy = "screen-wrapper"
                    if static:
                        status = (
                            "game-missing"
                            if chosen["row"]["integrity"] == "game-missing"
                            else "covered"
                        )
                    else:
                        status = "definition-dispatch"
                        reason = "use the screen's complete state dispatch behind its interactions"
            elif same_site_rendered:
                chosen = same_site_rendered[0]
                output_path = chosen["row"]["output_path"]
                state_id = chosen["row"]["state_id"]
                status = "game-missing" if chosen["row"]["integrity"] == "game-missing" else "covered"
                strategy = "site-image"
            elif rendered:
                # Never borrow one sibling output. A definition dispatch is
                # eligible only when every discovered state has a valid output
                # and participates in one exact, attribute-free dimension map.
                dispatch_ineligibility = dispatch_reason(str(definition_id or usage["usage_id"]), state_rows, usage)
                if dispatch_ineligibility:
                    native_scene = _native_incomplete_scene_result(definition, game_folder)
                    if native_scene is not None:
                        status, strategy, output_path, reason = native_scene
                    else:
                        status = "blocked-output"
                        strategy = "blocked-output"
                        reason = dispatch_ineligibility
                else:
                    chosen = rendered[0]
                    output_path = chosen["row"]["output_path"]
                    state_id = chosen["row"]["state_id"]
                    status = "definition-dispatch"
                    strategy = "definition-dispatch"
                    reason = "no exact same-site output; use the definition's complete state dispatch"
            else:
                if direct_cache_key not in component_cache:
                    component_cache[direct_cache_key] = _direct_component_result(
                        definition, game_folder
                    )
                direct_component = component_cache[direct_cache_key]
                if direct_component is not None:
                    status, strategy, output_path, reason = direct_component
                    if usage["statement"] == "show_screen":
                        strategy = "screen-wrapper"
                else:
                    if direct_cache_key not in guard_cache:
                        guard_cache[direct_cache_key] = _direct_art_guard_result(
                            definition, definitions, game_folder
                        )
                    direct_guard = guard_cache[direct_cache_key]
                    if direct_guard is not None:
                        status, strategy, output_path, reason = direct_guard
                    elif _is_gui_stripped_only(definition, definitions):
                        status = "gui-filtered"
                        strategy = "gui-filtered"
                        reason = "all visual components were declared GUI; native interactions are retained"
                        gui_filtered += 1
                    else:
                        direct = _direct_asset_result(usage, game_folder)
                        if direct is not None:
                            status, strategy, output_path, reason = direct
                        else:
                            status = "blocked-output"
                            strategy = "blocked-output"
                            reason = "no rendered eligible output"
            if status in _ACCEPTED_USAGE_STATUSES and status not in (
                "gui-filtered",
                "non-visual-noop",
            ):
                covered += 1
            elif status not in ("gui-filtered", "non-visual-noop"):
                blocked += 1
            evidence = {
                "reason": reason,
                "invalid_state_ids": [state["row"]["state_id"] for state in invalid_matches],
                "integrity_verdicts": sorted(
                    {
                        str(state["row"]["integrity"])
                        for state in invalid_matches
                    }
                ),
                "same_site_state_ids": [state["row"]["state_id"] for state in same_site_rendered],
                "dispatch_state_ids": (
                    [state["row"]["state_id"] for state in rendered]
                    if status == "definition-dispatch"
                    else []
                ),
                "output_aliases": {
                    str(state["row"]["state_id"]): str(state["metadata"]["output_alias_state_id"])
                    for state in state_rows
                    if state["metadata"].get("output_alias_state_id")
                },
            }
            conn.execute(
                """
                UPDATE definition_usages
                SET state_id = ?, output_path = ?, status = ?, strategy = ?, reason_json = ?
                WHERE usage_id = ?
                """,
                (state_id, output_path, status, strategy, canonical_json(evidence), usage["usage_id"]),
            )

        lifecycle = conn.execute("SELECT lifecycle FROM runs WHERE run_id = ?", (run_id,)).fetchone()[0]
        report = {
            "apply_ready": blocked == 0 and lifecycle == "complete" and covered > 0,
            "covered_usages": covered,
            "blocked_usages": blocked,
            "gui_filtered_usages": gui_filtered,
            "non_visual_usages": non_visual,
            "substitution_status": "ready" if blocked == 0 and covered > 0 else "partial",
        }
        run = conn.execute("SELECT metrics_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        try:
            metrics = json.loads(run["metrics_json"] or "{}")
        except json.JSONDecodeError:
            metrics = {}
        metrics["substitution"] = report
        conn.execute(
            "UPDATE runs SET apply_ready = ?, metrics_json = ? WHERE run_id = ?",
            (int(report["apply_ready"]), canonical_json(metrics), run_id),
        )
    return SubstitutionResult(
        apply_ready=bool(report["apply_ready"]),
        covered_usages=covered,
        blocked_usages=blocked,
        gui_filtered_usages=gui_filtered,
        non_visual_usages=non_visual,
    )


def substitution_matrix(conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    """Return the public usage matrix with source and output evidence."""
    rows = conn.execute(
        """
        SELECT u.*, s.source_file, s.source_line, s.label, s.statement
        FROM definition_usages u JOIN sites s ON s.site_id = u.site_id
        WHERE u.run_id = ?
        ORDER BY s.source_file, s.source_line, u.usage_id
        """,
        (run_id,),
    ).fetchall()
    return [
        {
            "usage_id": row["usage_id"],
            "definition_id": row["definition_id"],
            "state_id": row["state_id"],
            "source_file": row["source_file"],
            "source_line": row["source_line"],
            "label": row["label"],
            "statement": row["statement"],
            "raw_name": row["raw_name"],
            "layer": row["layer"],
            "zorder": row["zorder"],
            "behind": json.loads(row["behind_json"] or "[]"),
            "at_list": json.loads(row["at_list_json"] or "[]"),
            "dynamic_expression": row["dynamic_expression"],
            "transition_expr": row["transition_expr"],
            "attributes": json.loads(row["attributes_json"] or "[]"),
            "cumulative_attrs": json.loads(row["cumulative_attrs_json"] or "[]"),
            "status": row["status"],
            "strategy": row["strategy"],
            "output_path": row["output_path"],
            "reason": json.loads(row["reason_json"] or "{}"),
            "apply_ready": row["status"] in _ACCEPTED_USAGE_STATUSES,
        }
        for row in rows
    ]
