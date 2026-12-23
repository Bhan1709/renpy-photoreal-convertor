"""Interaction-preserving Ren'Py screen wrapper emission.

The source applicator must supply an interaction-only body with the original
baked ``add`` statements removed. This module never turns a call/show-screen
site into a plain image and rejects leftover adds rather than risking a
chimeric original-plus-composite render.
"""

from __future__ import annotations

import ast
import json
import keyword
import re
import textwrap
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ..storage.db import stable_hash
from ..storage.paths import output_path_identity
from .dispatch import (
    DispatchState,
    _validate,
    state_image_definition,
    state_image_name,
)

_SCREEN_HEADER = re.compile(r"screen\s+([A-Za-z_]\w*)\s*(\(.*\))?\s*:")
_CONTROL_FLOW = frozenset({"if", "elif", "else", "for", "while"})


@dataclass(frozen=True)
class InteractionBody:
    source: str
    removed_adds: int


@dataclass(frozen=True)
class ScreenDefinition:
    name: str
    header: str
    body: str
    start_line: int
    end_line: int


@dataclass
class _BodyNode:
    text: str
    indent: int
    line: int
    children: list[_BodyNode] = field(default_factory=list)

    @property
    def comment(self) -> bool:
        return self.text.lstrip().startswith("#")

    @property
    def blank(self) -> bool:
        return not self.text.strip()

    @property
    def block(self) -> bool:
        return bool(self.text.strip()) and not self.comment and self.text.rstrip().endswith(":")

    @property
    def keyword(self) -> str:
        return self.text.strip().split(None, 1)[0].rstrip(":")

    @property
    def add(self) -> bool:
        stripped = self.text.strip()
        return stripped == "add" or stripped.startswith("add ")


def _parse_body(source: str) -> _BodyNode:
    root = _BodyNode("", -1, 0)
    stack = [root]
    for line_number, raw in enumerate(textwrap.dedent(source).splitlines(), 1):
        leading = raw[: len(raw) - len(raw.lstrip())]
        if "\t" in leading:
            raise ValueError(f"tab indentation is unsupported at body line {line_number}")
        indent = len(leading)
        if not raw.strip():
            stack[-1].children.append(_BodyNode("", indent, line_number))
            continue
        while len(stack) > 1 and indent <= stack[-1].indent:
            stack.pop()
        node = _BodyNode(raw[indent:], indent, line_number)
        stack[-1].children.append(node)
        if node.block:
            stack.append(node)
    return root


def _has_code(nodes: list[_BodyNode]) -> bool:
    return any(not node.blank and not node.comment for node in nodes)


def _count_adds(nodes: list[_BodyNode]) -> int:
    return sum(int(node.add) + _count_adds(node.children) for node in nodes)


def _remove_baked_adds(
    node: _BodyNode,
    ancestors: tuple[str, ...] = (),
) -> int:
    retained: list[_BodyNode] = []
    removed = 0
    for child in node.children:
        if child.add:
            if any(keyword not in _CONTROL_FLOW for keyword in ancestors):
                raise ValueError(
                    f"add at body line {child.line} is inside a layout or interaction; "
                    "removing it could change layout or behavior"
                )
            removed += 1 + _count_adds(child.children)
            continue
        if child.blank or child.comment:
            retained.append(child)
            continue
        next_ancestors = ancestors + (child.keyword,) if child.block else ancestors
        removed += _remove_baked_adds(child, next_ancestors)
        if child.block and not _has_code(child.children):
            child.children.append(_BodyNode("pass", child.indent + 4, child.line))
        retained.append(child)
    node.children = retained
    return removed


def _render_body(nodes: list[_BodyNode]) -> list[str]:
    lines: list[str] = []
    for node in nodes:
        lines.append("" if node.blank else " " * node.indent + node.text)
        lines.extend(_render_body(node.children))
    return lines


def extract_interaction_body(source: str) -> InteractionBody:
    """Remove only root/control-flow artwork from a screen body.

    A mixed layout containing both baked artwork and retained displayables is
    rejected: deleting an add there could change the layout of buttons or text.
    """
    root = _parse_body(source)
    removed = _remove_baked_adds(root)
    return InteractionBody("\n".join(_render_body(root.children)) + "\n", removed)


def find_screen_definitions(source: str, name: str | None = None) -> tuple[ScreenDefinition, ...]:
    """Locate top-level, single-line screen definitions and their source spans."""
    lines = source.splitlines(keepends=True)
    starts: list[tuple[int, re.Match[str]]] = []
    for index, line in enumerate(lines):
        if line[:1].isspace():
            continue
        match = _SCREEN_HEADER.fullmatch(line.strip())
        if match is not None and (name is None or match.group(1) == name):
            starts.append((index, match))
    definitions: list[ScreenDefinition] = []
    for start, match in starts:
        end = start + 1
        while end < len(lines) and (not lines[end].strip() or lines[end][:1].isspace()):
            end += 1
        definitions.append(
            ScreenDefinition(
                name=match.group(1),
                header=lines[start].strip(),
                body="".join(lines[start + 1 : end]),
                start_line=start,
                end_line=end,
            )
        )
    return tuple(definitions)


def _condition(overrides: dict[str, object]) -> str:
    terms: list[str] = []
    for name, value in sorted(overrides.items()):
        if not name.isidentifier() or keyword.iskeyword(name):
            raise ValueError(f"invalid screen dispatch variable: {name!r}")
        # Screen scope is intentionally used directly: it includes both store
        # variables and the public wrapper's arguments.
        terms.append(f"str({name}) == {str(value)!r}")
    return " and ".join(terms)


_NESTED_PROPERTY = re.compile(
    r"^(?P<prefix>\s*(?:child|idle|hover|selected_idle|selected_hover|insensitive)\s+)"
    r"(?P<literal>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')"
    r"(?P<suffix>\s*(?:#.*)?)$"
)


def _nested_plan(
    screen_name: str,
    image_name: str,
    states: tuple[DispatchState, ...],
    *,
    game_folder: Path | None,
) -> tuple[str, list[str], list[str]] | None:
    """Build a screen-local child substitution with a safe native fallback.

    Only exact execution states are converted. Any unobserved condition returns
    the original registered child, so a partial hover capture can never break a
    drag/button or select an invented default. Attribute-bearing children stay
    native here; their global attribute adapter remains the correct adapter when
    they also have a direct usage.
    """
    if not states or any(state.empty or state.attributes for state in states):
        return None
    definitions = [
        state_image_definition(state, game_folder=game_folder) for state in states
    ]
    if len(states) == 1 and not states[0].overrides:
        return json.dumps(state_image_name(states[0])), definitions, []
    if any(not state.overrides for state in states):
        return None
    dimensions = sorted(set().union(*(state.overrides.keys() for state in states)))
    if any(not name.isidentifier() or keyword.iskeyword(name) for name in dimensions):
        return None
    seen: dict[tuple[tuple[str, str], ...], tuple[object, ...]] = {}
    for state in states:
        identity = tuple(
            sorted((str(key), str(value)) for key, value in state.overrides.items())
        )
        outcome = (state.output_path, state.origin_x, state.origin_y)
        if identity in seen and seen[identity] != outcome:
            return None
        seen[identity] = outcome
    ordered = sorted(states, key=lambda state: (-len(state.overrides), state.state_id))
    function_name = "ce_nested_" + stable_hash(
        {"screen": screen_name, "child": image_name}
    )[:16]
    init_lines = [f"    def {function_name}(st, at, ce_values):"]
    emitted: set[tuple[tuple[str, str], ...]] = set()
    for state in ordered:
        identity = tuple(
            sorted((str(key), str(value)) for key, value in state.overrides.items())
        )
        if identity in emitted:
            continue
        emitted.add(identity)
        condition = " and ".join(
            f"str(ce_values.get({key!r})) == {str(value)!r}"
            for key, value in identity
        )
        keyword_ = "if" if len(emitted) == 1 else "elif"
        init_lines.append(f"        {keyword_} {condition}:")
        init_lines.append(f"            return {state_image_name(state)!r}, None")
    # Native fallback is deliberate: it is the original child, never a default
    # composite. Unknown values therefore remain interactive and visually whole.
    init_lines.append(f"        return {image_name!r}, None")
    values = ", ".join(f"{name!r}: {name}" for name in dimensions)
    expression = f"DynamicDisplayable({function_name}, ce_values={{{values}}})"
    return expression, definitions, init_lines


def _replace_nested_image(
    line: str,
    expressions: Mapping[str, str],
) -> str:
    """Replace one simple screen-language image property, preserving layout."""
    match = _NESTED_PROPERTY.fullmatch(line)
    if match is None:
        return line
    try:
        image_name = ast.literal_eval(match.group("literal"))
    except (SyntaxError, ValueError):
        return line
    if not isinstance(image_name, str):
        return line
    expression = expressions.get(image_name)
    if expression is None:
        return line
    return match.group("prefix") + expression + match.group("suffix")


def _interaction_lines(
    interaction_body: str,
    nested_expressions: Mapping[str, str] | None = None,
) -> list[str]:
    if not interaction_body.strip():
        raise ValueError("an interaction wrapper requires a non-empty retained body")
    body = textwrap.dedent(interaction_body).strip("\n")
    if not any(line.strip() and not line.lstrip().startswith("#") for line in body.splitlines()):
        raise ValueError("an interaction wrapper requires retained executable statements")
    lines: list[str] = []
    nested_expressions = nested_expressions or {}
    for line in body.splitlines():
        stripped = line.strip()
        if stripped == "add" or stripped.startswith("add "):
            raise ValueError("interaction body contains a baked add statement")
        if stripped.startswith("screen "):
            raise ValueError("nested screen definitions are not valid interaction bodies")
        line = _replace_nested_image(line, nested_expressions)
        lines.append("    " + line if line.strip() else "")
    return lines


def _validate_partial(states: tuple[DispatchState, ...]) -> None:
    seen: dict[tuple[tuple[str, str], ...], tuple[object, ...]] = {}
    grounded_base_id: str | None = None
    for state in states:
        if not state.overrides:
            if not state.grounded_base:
                raise ValueError(f"state {state.state_id} has no symbolic dispatch dimensions")
            if grounded_base_id is not None:
                raise ValueError("screen dispatch has multiple runtime base states")
            grounded_base_id = state.state_id
            continue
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
        else:
            seen[identity] = outcome


def emit_screen_wrapper(
    screen_header: str,
    interaction_body: str,
    states: tuple[DispatchState, ...],
    *,
    game_folder: Path | None = None,
    nested_states: Mapping[str, tuple[DispatchState, ...]] | None = None,
    allow_art_only: bool = False,
) -> str:
    """Wrap a dynamic/static composite behind retained screen interactions.

    ``screen_header`` retains the public name and complete parameter list. The
    internal screen deliberately has no parameters so Ren'Py ``use`` inherits
    the wrapper scope without evaluating argument defaults a second time.
    """
    match = _SCREEN_HEADER.fullmatch(screen_header.strip())
    if match is None:
        raise ValueError(f"invalid screen header: {screen_header!r}")
    screen_name = match.group(1)
    if not states:
        raise ValueError(f"no valid rendered states for screen {screen_name}")

    static = len(states) == 1 and not states[0].overrides
    partial = len({frozenset(state.overrides) for state in states}) > 1
    if not static:
        if partial:
            _validate_partial(states)
        else:
            _validate(screen_name, states)
    unique: dict[tuple[tuple[str, str], ...], DispatchState] = {}
    for state in states:
        identity = tuple(
            sorted((str(key), str(value)) for key, value in state.overrides.items())
        )
        unique.setdefault(identity, state)
    states = tuple(unique.values())
    nested_expressions: dict[str, str] = {}
    nested_definitions: list[str] = []
    nested_init: list[str] = []
    for image_name, child_states in sorted((nested_states or {}).items()):
        plan = _nested_plan(
            screen_name,
            image_name,
            child_states,
            game_folder=game_folder,
        )
        if plan is None:
            continue
        expression, definitions, init_lines = plan
        nested_expressions[image_name] = expression
        nested_definitions.extend(definitions)
        nested_init.extend(init_lines)
    art_only = allow_art_only and not any(
        line.strip() and not line.lstrip().startswith("#")
        for line in textwrap.dedent(interaction_body).splitlines()
    )
    retained = (
        [] if art_only else _interaction_lines(interaction_body, nested_expressions)
    )
    interaction_name = f"ce_{screen_name}_interactions"
    error_function = "ce_unmapped_screen_" + stable_hash({"screen": screen_name})[:16]
    ambiguous_function = "ce_ambiguous_screen_" + stable_hash({"screen": screen_name})[:16]

    lines = [
        state_image_definition(state, game_folder=game_folder)
        for state in states
        if not state.empty
    ]
    lines.extend(nested_definitions)
    lines = list(dict.fromkeys(lines))
    if nested_init:
        lines.extend(["", "init python:", *nested_init])
    if not static:
        dimensions = sorted(
            set().union(*(state.overrides.keys() for state in states))
            if partial
            else states[0].overrides
        )
        values = ", ".join(f"{name!r}: str({name})" for name in dimensions)
        message = f"Unmapped composite state for screen {screen_name}: %s"
        lines.extend(
            [
                "",
                "init python:",
                f"    def {error_function}(values):",
                f"        raise Exception({message!r} % (values,))",
            ]
        )
    if partial:
        message = f"Ambiguous composite states for screen {screen_name}: %s"
        lines.extend(
            [
                f"    def {ambiguous_function}(values):",
                f"        raise Exception({message!r} % (values,))",
            ]
        )

    lines.extend(["", screen_header.strip()])
    if static:
        if not states[0].empty:
            lines.append(f'    add "{state_image_name(states[0])}"')
    elif partial:
        matches = "ce_matches_" + stable_hash({"screen": screen_name})[:16]
        selected = "ce_selected_" + stable_hash({"screen": screen_name})[:16]
        grounded_base = next(
            (state for state in states if state.grounded_base and not state.overrides),
            None,
        )
        lines.append(f"    $ {matches} = []")
        ordered_states = sorted(
            (state for state in states if state.overrides),
            key=lambda state: (-len(state.overrides), state.state_id),
        )
        for state in ordered_states:
            lines.append(f"    if {_condition(state.overrides)}:")
            selected_image = "" if state.empty else state_image_name(state)
            lines.append(f'        $ {matches}.append("{selected_image}")')
        lines.append(f"    if len({matches}) == 0:")
        if grounded_base is None:
            lines.append(f"        $ {error_function}({{{values}}})")
        elif not grounded_base.empty:
            lines.append(f'        add "{state_image_name(grounded_base)}"')
        else:
            lines.append("        pass")
        lines.extend(
            [
                f"    elif len({matches}) > 1:",
                f"        $ {ambiguous_function}({matches})",
                "    else:",
                f"        $ {selected} = {matches}[0]",
                f"        if {selected}:",
                f"            add {selected}",
            ]
        )
    else:
        for index, state in enumerate(states):
            keyword_ = "if" if index == 0 else "elif"
            lines.append(f"    {keyword_} {_condition(state.overrides)}:")
            if state.empty:
                lines.append("        pass")
            else:
                lines.append(f'        add "{state_image_name(state)}"')
        lines.extend(["    else:", f"        $ {error_function}({{{values}}})"])
    if not art_only:
        lines.extend([f"    use {interaction_name}", "", f"screen {interaction_name}:"])
        lines.extend(retained)
    return "\n".join(lines) + "\n"


_ART_VIEWPORT_PROPERTIES = frozenset(
    {
        "xalign",
        "yalign",
        "xysize",
        "child_size",
        "xinitial",
        "yinitial",
        "draggable",
        "mousewheel",
        "arrowkeys",
        "pagekeys",
        "scrollbars",
        "spacing",
        "transpose",
        "area",
        "offset",
        "adjustment",
        "edgescroll",
    }
)


def _conflicting_override_identities(
    states: tuple[DispatchState, ...],
) -> set[tuple[tuple[str, str], ...]]:
    seen: dict[tuple[tuple[str, str], ...], tuple[object, ...]] = {}
    conflicts: set[tuple[tuple[str, str], ...]] = set()
    for state in states:
        identity = tuple(
            sorted((str(key), str(value)) for key, value in state.overrides.items())
        )
        outcome = (
            state.visual_key,
            output_path_identity(state.output_path),
            state.origin_x,
            state.origin_y,
        )
        if identity not in seen:
            seen[identity] = outcome
            continue
        previous = seen[identity]
        same_visual = previous[0] is not None and previous[0] == outcome[0]
        same_output = previous[1] == outcome[1]
        if previous[2:] != outcome[2:] or not (same_visual or same_output):
            conflicts.add(identity)
    return conflicts


def _emit_art_viewport_wrapper(
    screen_header: str,
    original_body: str,
    states: tuple[DispatchState, ...],
    *,
    game_folder: Path | None,
) -> str | None:
    """Preserve a whole-screen art-only viewport with one composite child.

    This is deliberately narrower than mixed-layout extraction. Every viewport
    descendant must be artwork, control flow, a comment/blank/pass, or a known
    viewport property. Buttons, text, timers, and other layout containers keep
    the screen on the conservative native path.
    """
    match = _SCREEN_HEADER.fullmatch(screen_header.strip())
    if match is None:
        return None
    root = _parse_body(original_body)
    candidates = [
        node for node in root.children if not node.blank and not node.comment
    ]
    if len(candidates) != 1 or candidates[0].keyword != "viewport":
        return None
    viewport = candidates[0]
    if not _count_adds(viewport.children):
        return None

    def art_only(node: _BodyNode, *, direct: bool = False) -> bool:
        if node.blank or node.comment or node.add or node.text.strip() == "pass":
            return True
        if node.keyword in _CONTROL_FLOW and node.block:
            return all(art_only(child) for child in node.children)
        return (
            direct
            and not node.block
            and node.keyword in _ART_VIEWPORT_PROPERTIES
        )

    if any(not art_only(child, direct=True) for child in viewport.children):
        return None
    properties = [
        "        " + child.text
        for child in viewport.children
        if not child.blank
        and not child.comment
        and not child.block
        and child.keyword in _ART_VIEWPORT_PROPERTIES
    ]
    screen_name = match.group(1)
    art_screen = f"ce_{screen_name}_art"
    conflicts = _conflicting_override_identities(states)
    native_conditions: list[DispatchState] = []
    if conflicts:
        seen: set[tuple[tuple[str, str], ...]] = set()
        for state in states:
            identity = tuple(
                sorted(
                    (str(key), str(value))
                    for key, value in state.overrides.items()
                )
            )
            if identity in conflicts and identity not in seen:
                if not state.overrides:
                    # A base-state conflict has no exact condition to guard.
                    return None
                seen.add(identity)
                native_conditions.append(state)
        states = tuple(
            state
            for state in states
            if tuple(
                sorted(
                    (str(key), str(value))
                    for key, value in state.overrides.items()
                )
            )
            not in conflicts
        )
        if not states:
            return None
    generated = emit_screen_wrapper(
        f"screen {art_screen}:",
        "",
        states,
        game_folder=game_folder,
        allow_art_only=True,
    )
    outer_lines = ["", screen_header.strip()]
    if native_conditions:
        original_lines = textwrap.dedent(original_body).strip("\n").splitlines()
        for index, state in enumerate(native_conditions):
            keyword_ = "if" if index == 0 else "elif"
            outer_lines.append(f"    {keyword_} {_condition(state.overrides)}:")
            outer_lines.extend(
                "        " + line if line.strip() else "" for line in original_lines
            )
        outer_lines.extend(["    else:", f"        use {art_screen}"])
    else:
        outer_lines.extend(
            [
                f"    {viewport.text}",
                *properties,
                f"        use {art_screen}",
            ]
        )
    return generated + "\n".join(outer_lines) + "\n"


def emit_screen_wrapper_from_body(
    screen_header: str,
    original_body: str,
    states: tuple[DispatchState, ...],
    *,
    game_folder: Path | None = None,
    nested_states: Mapping[str, tuple[DispatchState, ...]] | None = None,
) -> str:
    """Extract safe interaction statements and emit a complete screen wrapper."""
    art_viewport = _emit_art_viewport_wrapper(
        screen_header,
        original_body,
        states,
        game_folder=game_folder,
    )
    if art_viewport is not None:
        return art_viewport
    interaction = extract_interaction_body(original_body)
    return emit_screen_wrapper(
        screen_header,
        interaction.source,
        states,
        game_folder=game_folder,
        nested_states=nested_states,
        allow_art_only=interaction.removed_adds > 0,
    )
