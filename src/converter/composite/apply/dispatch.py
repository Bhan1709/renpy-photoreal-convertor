"""Definition-level dynamic displayable dispatch for composite states.

This dispatcher supports variable-only definitions. Static and combined
image-attribute states use ``attributes.py`` so Ren'Py's cumulative attribute
resolution remains intact.
"""

from __future__ import annotations

import json
import keyword
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..storage.db import open_frontiers, stable_hash
from ..storage.evidence import is_gui_emptied_state, merge_output_alias_metadata
from ..storage.matrix import output_aliases
from ..storage.paths import output_path_identity


@dataclass(frozen=True)
class DispatchState:
    state_id: str
    output_path: str
    overrides: dict[str, Any] = field(default_factory=dict)
    state_tag: str | None = None
    attributes: tuple[str, ...] = ()
    visual_key: str | None = None
    output_state_id: str | None = None
    grounded_base: bool = False
    origin_x: int = 0
    origin_y: int = 0
    # Execution proved this screen state has no static artwork. It needs an
    # explicit no-add branch, not a transparent placeholder or a native screen.
    empty: bool = False


def state_image_name(state: DispatchState) -> str:
    return "ce_state_" + stable_hash(
        {"state": state.state_id, "output": output_path_identity(state.output_path)}
    )[:16]


def _json_object(raw: str, *, state_id: str) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid metadata for dispatch state {state_id}") from exc
    if not isinstance(value, dict):
        raise TypeError(f"non-object metadata for dispatch state {state_id}")
    return value


def _render_origin(metadata: dict[str, Any], *, state_id: str) -> tuple[int, int]:
    raw = metadata.get("render_origin") or {}
    if not isinstance(raw, dict):
        raise TypeError(f"invalid render origin for dispatch state {state_id}")
    try:
        return int(raw.get("x", 0) or 0), int(raw.get("y", 0) or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid render origin for dispatch state {state_id}") from exc


def load_definition_states(
    conn: sqlite3.Connection,
    definition_id: str,
    *,
    include_interaction_empty: bool = False,
) -> tuple[DispatchState, ...]:
    """Load a complete variable-only dispatch or explain why it is ineligible."""
    definition = conn.execute(
        """
        SELECT d.run_id, r.lifecycle, d.metadata_json AS definition_metadata_json
        FROM definitions d JOIN runs r ON r.run_id = d.run_id
        WHERE d.definition_id = ?
        """,
        (definition_id,),
    ).fetchone()
    if definition is None:
        raise ValueError(f"unknown definition: {definition_id}")
    if definition["lifecycle"] != "complete":
        raise ValueError("definition dispatch requires a complete exploration run")
    if open_frontiers(conn, definition["run_id"]):
        raise ValueError("definition dispatch requires exhausted exploration frontiers")
    definition_metadata = _json_object(
        definition["definition_metadata_json"], state_id=definition_id
    )

    rows = conn.execute(
        """
        SELECT state_id, visual_key, output_path, status, integrity, coverage,
               attrs_json, components_json, metadata_json
        FROM states WHERE definition_id = ? ORDER BY state_key
        """,
        (definition_id,),
    ).fetchall()
    aliases = output_aliases(conn, definition_id)
    states: list[DispatchState] = []
    for row in rows:
        state_id = str(row["state_id"])
        metadata = _json_object(row["metadata_json"], state_id=state_id)
        if (
            is_gui_emptied_state(definition_metadata, metadata)
            or row["integrity"] == "invalid-unreachable"
            or (
                row["integrity"] == "unsupported"
                and metadata.get("grounded_by")
            )
        ):
            continue
        output_path = row["output_path"]
        output_state_id = None
        status = row["status"]
        alias = aliases.get(state_id)
        if alias is not None:
            output_path, output_state_id = alias
            status = "rendered"
            target = conn.execute(
                "SELECT metadata_json FROM states WHERE state_id = ?",
                (output_state_id,),
            ).fetchone()
            target_metadata: dict[str, Any] = {}
            if target is not None:
                target_metadata = _json_object(
                    target["metadata_json"], state_id=output_state_id
                )
            metadata = merge_output_alias_metadata(
                metadata, target_metadata, target_id=output_state_id
            )
        if row["coverage"] == "unresolved" and not output_path:
            continue
        interaction_empty = bool(
            include_interaction_empty
            and metadata.get("interaction_only")
            and row["integrity"] in ("valid", "game-missing")
            and (row["components_json"] or "[]") == "[]"
            and not output_path
        )
        if (
            row["integrity"] in ("valid", "game-missing")
            and (row["components_json"] or "[]") == "[]"
            and not output_path
            and not interaction_empty
        ):
            continue
        if not interaction_empty and (
            status not in ("rendered", "cached")
            or row["integrity"] not in ("valid", "game-missing", "unresolved")
            or not output_path
        ):
            raise ValueError(
                f"state {state_id} is not a valid rendered dispatch output "
                f"({row['status']}, {row['integrity']})"
            )
        try:
            attributes = json.loads(row["attrs_json"] or "[]")
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid attributes for dispatch state {state_id}") from exc
        if not isinstance(attributes, list):
            raise TypeError(f"non-list attributes for dispatch state {state_id}")
        origin_x, origin_y = _render_origin(metadata, state_id=state_id)
        states.append(
            DispatchState(
                state_id=state_id,
                output_path=str(output_path or ""),
                overrides=dict(metadata.get("symbolic_overrides") or {}),
                state_tag=metadata.get("state_tag"),
                attributes=tuple(str(attribute) for attribute in attributes),
                visual_key=str(row["visual_key"]),
                output_state_id=output_state_id,
                grounded_base=(
                    metadata.get("suffix") == "__base"
                    and not metadata.get("symbolic_overrides")
                ),
                origin_x=origin_x,
                origin_y=origin_y,
                empty=interaction_empty,
            )
        )
    unique: dict[tuple[Any, ...], DispatchState] = {}
    for state in states:
        identity = (
            state.attributes,
            tuple(sorted((str(key), str(value)) for key, value in state.overrides.items())),
            output_path_identity(state.output_path),
            state.origin_x,
            state.origin_y,
        )
        unique.setdefault(identity, state)
    return tuple(unique.values())


def _condition(overrides: dict[str, Any]) -> str:
    # runtime_export records str(value), so compare the same representation
    # instead of guessing whether the original store value was 0 or "0".
    return " and ".join(
        f"str(getattr(renpy.store, {name!r})) == {str(value)!r}"
        for name, value in sorted(overrides.items())
    )


def _relpath(output_path: str, game_folder: Path | None) -> str:
    raw = output_path.replace("\\", "/")
    if game_folder is not None:
        try:
            return Path(raw).relative_to(game_folder).as_posix()
        except ValueError:
            pass
    marker = "/composites/"
    if marker in raw:
        return "composites/" + raw.split(marker, 1)[1]
    return "composites/" + Path(raw).name


def image_expression(
    output_path: str,
    game_folder: Path | None,
    origin: tuple[int, int] = (0, 0),
) -> str:
    """Return an image expression that restores the renderer's game-space origin."""
    path = json.dumps(_relpath(output_path, game_folder))
    origin_x, origin_y = origin
    if origin_x or origin_y:
        return (
            f"Transform({path}, xoffset={int(origin_x)}, "
            f"yoffset={int(origin_y)})"
        )
    return path


def state_image_definition(
    state: DispatchState, *, game_folder: Path | None = None
) -> str:
    expression = image_expression(
        state.output_path,
        game_folder,
        (state.origin_x, state.origin_y),
    )
    return f"image {state_image_name(state)} = {expression}"


def _validate(image_name: str, states: tuple[DispatchState, ...]) -> None:
    if not states:
        raise ValueError(f"no valid rendered states for {image_name}")
    name_parts = image_name.split()
    if not name_parts or any(
        not part.isidentifier() or keyword.iskeyword(part) for part in name_parts
    ):
        raise ValueError(f"invalid Ren'Py image name: {image_name!r}")

    dimensions: frozenset[str] | None = None
    seen: dict[tuple[tuple[str, str], ...], tuple[Any, ...]] = {}
    for state in states:
        if state.attributes:
            raise ValueError("attribute-bearing states require the attribute dispatch emitter")
        keys = frozenset(str(key) for key in state.overrides)
        if not keys:
            raise ValueError(
                f"state {state.state_id} has no symbolic dimensions; "
                "a catch-all default is forbidden"
            )
        if dimensions is None:
            dimensions = keys
        elif keys != dimensions:
            raise ValueError("dispatch states use inconsistent symbolic dimensions")
        identity = tuple(sorted((str(key), str(value)) for key, value in state.overrides.items()))
        outcome = (
            state.visual_key,
            output_path_identity(state.output_path),
            state.origin_x,
            state.origin_y,
        )
        if identity in seen:
            previous = seen[identity]
            same_visual = previous[0] is not None and previous[0] == outcome[0]
            same_output = previous[1] == outcome[1]
            if previous[2:] != outcome[2:] or not (same_visual or same_output):
                raise ValueError(f"duplicate dispatch condition for state {state.state_id}")
            continue
        seen[identity] = outcome


def emit_definition_dispatch(
    image_name: str,
    states: tuple[DispatchState, ...],
    *,
    game_folder: Path | None = None,
) -> str:
    """Emit an exact finite DynamicDisplayable mapping for one Ren'Py image.

    Unknown combinations raise an explicit error rather than silently showing a
    default or incomplete composite. Attribute-bearing states are rejected by
    ``load_definition_states`` until their dedicated adapter is available.
    """
    if any(state.empty for state in states):
        raise ValueError("interaction-only empty states require a screen wrapper")
    _validate(image_name, states)
    # Validation has proved every repeated condition visually equivalent.
    # Emit it once even when legacy rows spell the same path differently or
    # use different visual-key versions for the same canonical output.
    unique: dict[tuple[tuple[str, str], ...], DispatchState] = {}
    for state in states:
        identity = tuple(
            sorted((str(key), str(value)) for key, value in state.overrides.items())
        )
        unique.setdefault(identity, state)
    states = tuple(unique.values())
    function_name = "ce_dispatch_" + stable_hash({"image": image_name})[:16]
    lines: list[str] = []
    for state in states:
        lines.append(state_image_definition(state, game_folder=game_folder))
    lines.extend(["", "init python:", f"    def {function_name}(st, at):"])
    for index, state in enumerate(states):
        keyword_ = "if" if index == 0 else "elif"
        lines.append(f"        {keyword_} {_condition(state.overrides)}:")
        lines.append(f'            return "{state_image_name(state)}", None')

    dimensions = sorted(str(key) for key in states[0].overrides)
    values = ", ".join(
        f"{name!r}: str(getattr(renpy.store, {name!r}))" for name in dimensions
    )
    message = f"Unmapped composite state for {image_name}: %s"
    lines.extend(
        [
            f"        raise Exception({message!r} % ({{{values}}},))",
            "init 1000:",
            f"    image {image_name} = DynamicDisplayable({function_name})",
        ]
    )
    return "\n".join(lines) + "\n"
