"""Bounded lexical scan of Ren'Py sources for visual statement candidates.

This module never decides what can be displayed.  It only proposes a small,
deterministic set of states for the runtime oracle to validate.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from ...utility.immutability import JsonValue, freeze_mapping
from ...utility.safe_paths import resolve_under_root

_VISUAL_RE = re.compile(
    r"^\s*(?P<kind>scene|show|hide)\s+(?P<rest>.+?)\s*$", re.IGNORECASE
)
_CALL_SCREEN_RE = re.compile(
    r"^\s*call\s+screen\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\b",
    re.IGNORECASE,
)
_SCREEN_RE = re.compile(r"^\s*screen\s+([A-Za-z_][A-Za-z0-9_]*)\b")
_DEFAULT_RE = re.compile(
    r"^\s*default\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?P<value>.+?)\s*$"
)
_ASSIGN_RE = re.compile(
    r"^\s*\$\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?P<value>.+?)\s*$"
)
_CONDITION_RE = re.compile(
    r"\b([A-Za-z_][A-Za-z0-9_]*)\s*(?P<operator>==|!=|<=|>=|<|>)\s*"
    r"(?P<value>\"[^\"]*\"|'[^']*'|[A-Za-z_][A-Za-z0-9_.]*|-?\d+(?:\.\d+)?)\b"
)
# One comparison chain, such as ``17 <= q1Stage <= 22``.
_CHAIN_TOKEN_RE = re.compile(
    r"(?P<operand>[A-Za-z_][A-Za-z0-9_]*|-?\d+(?:\.\d+)?|\"[^\"]*\"|'[^']*')"
    r"|(?P<operator><=|>=|==|!=|<|>)"
)
_FLIPPED_OPERATORS = MappingProxyType(
    {
        "==": "==",
        "!=": "!=",
        "<": ">",
        ">": "<",
        "<=": ">=",
        ">=": "<=",
    }
)
_TOKEN_RE = re.compile(r"\"[^\"]*\"|'[^']*'|[^\s]+")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_EXPRESSION_PREFIXES = ("im.", "Image(", "At(", "Solid(", "Null(", "LiveComposite(")
_STATEMENT_END_WORDS = frozenset(
    {"at", "as", "behind", "with", "onlayer", "zorder", "if", "else"}
)
# ``show text``/``show solid`` render no reusable asset, so they are not
# composite candidates even though they are syntactically visual statements.
_NON_ASSET_SHOWS = frozenset({"text", "solid", "null"})
# ``show expression``/``show image`` carry their operand instead of a tag.
_EXPRESSION_SHOWS = frozenset({"expression", "image"})
_IMAGE_DECL_RE = re.compile(r"^image\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*(?:=|$)")
_LAYERED_DECL_RE = re.compile(r"^layeredimage\s+(?P<name>.+?)\s*:")
_LAYERED_IF_RE = re.compile(r"^(?:if|elif)\s+(?P<condition>.+?):\s*$", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Python keywords that may appear in a condition but never name a store value.
_CONDITION_KEYWORDS = frozenset({"and", "or", "not", "in", "is", "True", "False", "None"})
_LITERAL_PATH_RE = re.compile(r"^(?:\"([^\"]+)\"|'([^']+)')")


@dataclass(frozen=True)
class ScriptFact:
    """One bounded fact extracted from an active script."""

    script: str
    line: int
    kind: str
    image_name: str
    attributes: tuple[str, ...] = ()
    store_state: Mapping[str, JsonValue] = field(
        default_factory=lambda: freeze_mapping({})
    )
    diagnostics: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConditionValue:
    """One literal value compared against a variable in a condition."""

    variable: str
    value: JsonValue
    operator: str = "=="


@dataclass(frozen=True)
class ConditionRequirement:
    """One comparison a condition arm asks the store to satisfy."""

    variable: str
    operator: str
    value: JsonValue


def _strip_comment(line: str) -> str:
    """Remove a Ren'Py comment without touching quoted text."""

    quote = ""
    escaped = False
    for index, character in enumerate(line):
        if escaped:
            escaped = False
            continue
        if character == "\\" and quote:
            escaped = True
            continue
        if quote:
            if character == quote:
                quote = ""
            continue
        if character in {'"', "'"}:
            quote = character
            continue
        if character == "#":
            return line[:index]
    return line


def _literal(value: str) -> JsonValue | None:
    """Parse one Python/Ren'Py literal, returning ``None`` when unsafe."""

    text = value.strip()
    if not text:
        return None
    if text.casefold() in {"true", "false", "none"}:
        return {"true": True, "false": False, "none": None}[text.casefold()]
    try:
        parsed = ast.literal_eval(text)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None
    if parsed is None or isinstance(parsed, (str, int, float, bool)):
        return parsed
    return None


def _unquote(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in {'"', "'"}:
        return token[1:-1]
    return token


@dataclass(frozen=True)
class ImageRegistry:
    """Declared image names, their compositor kind, and literal asset paths.

    The registry is derived from the same active scripts the runtime probe
    loads, so it only *proposes* a compositor.  The runtime remains the
    authority on what a name actually resolves to.

    ``conditions`` maps a layered-image name to the identifiers its ``if``
    and ``elif`` conditions read.  Those identifiers are the store variables
    that decide which layers the runtime selects, so they are the variables a
    candidate has to vary to reach a different visual outcome.

    ``arms`` maps a layered-image name to the raw text of its ``if`` and
    ``elif`` conditions, in declaration order.  One arm is one visual
    outcome, so the arm text is what lets the host propose a store state
    that reaches that arm instead of only one variable at a time.
    """

    layered: frozenset[str] = frozenset()
    plain: frozenset[str] = frozenset()
    paths: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    conditions: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    arms: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: MappingProxyType({})
    )

    def kind(self, name: str) -> str | None:
        """Return the compositor kind proposed for one declared image name."""

        if name in self.layered:
            return "layeredimage"
        if name in self.plain:
            return "expression"
        return None

    def source_path(self, name: str) -> str | None:
        """Return the literal asset path declared for one image name."""

        return self.paths.get(name)

    def condition_variables(self, name: str) -> tuple[str, ...]:
        """Return the identifiers read by one layered image's conditions."""

        return self.conditions.get(name, ())

    def condition_arms(self, name: str) -> tuple[str, ...]:
        """Return the raw condition text of one layered image's arms."""

        return self.arms.get(name, ())


@dataclass(frozen=True)
class CandidateScope:
    """Which visual classes may become composite candidates.

    ``background_prefixes`` names the asset directories that hold scene art.
    ``include_layered`` keeps every declared layered image regardless of where
    its layers live, because layered images are composite targets in their own
    right.
    """

    include_layered: bool = True
    background_prefixes: tuple[str, ...] = ("bgs/",)


def compositor_for_image(
    name: str,
    registry: ImageRegistry | None = None,
) -> str:
    """Classify one static image token as a proposer compositor only."""

    if name.startswith(_EXPRESSION_PREFIXES) or "/" in name or "\\" in name:
        return "expression"
    if registry is not None:
        kind = registry.kind(name)
        if kind is not None:
            return kind
    return "layeredimage"


def _statement_fact(
    script: str,
    line: int,
    kind: str,
    rest: str,
    store_state: Mapping[str, JsonValue],
) -> ScriptFact | None:
    text = rest.strip()
    # The colon terminates the Ren'Py statement.  It is never part of a tag,
    # so ``show you:`` names ``you`` and not ``you:``.
    if text.endswith(":"):
        text = text[:-1].rstrip()
    tokens = tuple(_TOKEN_RE.findall(text))
    if not tokens:
        return None
    lowered = tuple(token.casefold() for token in tokens)
    if lowered[0] == "screen":
        if len(tokens) < 2:
            return None
        name = _unquote(tokens[1])
        return ScriptFact(
            script=script,
            line=line,
            kind="show_screen",
            image_name=name,
            store_state=store_state,
            diagnostics=("static_screen_statement",),
        )
    if kind == "hide":
        return None
    if lowered[0] in _NON_ASSET_SHOWS:
        # ``show text``/``show solid`` render no reusable asset.
        return None
    if lowered[0] in _EXPRESSION_SHOWS:
        if len(tokens) < 2:
            return None
        raw = tokens[1]
        quoted = len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {'"', "'"}
        value = _unquote(raw)
        if not value:
            return None
        expression_diagnostics: list[str] = []
        if not quoted:
            # A computed operand cannot be resolved without the runtime.
            expression_diagnostics.append("dynamic_statement")
        return ScriptFact(
            script=script,
            line=line,
            kind=kind,
            image_name=value,
            attributes=(),
            store_state=store_state,
            diagnostics=tuple(expression_diagnostics),
        )

    name = _unquote(tokens[0]).rstrip(":")
    if not name or name.casefold() in {"screen", "window", "expression"}:
        return None
    diagnostics: list[str] = []
    if not _IDENTIFIER_RE.fullmatch(name):
        if name.startswith(_EXPRESSION_PREFIXES) or "/" in name or "\\" in name:
            diagnostics.append("expression_statement")
        else:
            diagnostics.append("dynamic_statement")
    if any(character in name for character in "$()[]{}"):
        diagnostics.append("dynamic_statement")
    attributes: list[str] = []
    for token in tokens[1:]:
        lowered_token = token.casefold()
        if lowered_token in _STATEMENT_END_WORDS:
            if lowered_token == "at":
                diagnostics.append("static_transform")
            break
        if token.startswith("--") or "=" in token:
            break
        attribute = _unquote(token)
        if _IDENTIFIER_RE.fullmatch(attribute):
            attributes.append(attribute)
        elif attribute:
            diagnostics.append("non_literal_attribute")
    return ScriptFact(
        script=script,
        line=line,
        kind=kind,
        image_name=name,
        attributes=tuple(attributes),
        store_state=store_state,
        diagnostics=tuple(diagnostics),
    )


def _scan_rpy(text: str, script: str) -> tuple[ScriptFact, ...]:
    facts: list[ScriptFact] = []
    state: dict[str, JsonValue] = {}
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = _strip_comment(raw_line).strip()
        if not line:
            continue

        screen_match = _SCREEN_RE.match(line)
        if screen_match is not None:
            facts.append(
                ScriptFact(
                    script=script,
                    line=line_number,
                    kind="screen",
                    image_name=screen_match.group(1),
                    store_state=freeze_mapping(state),
                )
            )
            continue

        default_match = _DEFAULT_RE.match(line)
        assign_match = _ASSIGN_RE.match(line) if not default_match else None
        match = default_match or assign_match
        if match is not None:
            value = _literal(match.group("value"))
            if value is not None:
                state[match.group(1)] = value
                if default_match is not None:
                    facts.append(
                        ScriptFact(
                            script=script,
                            line=line_number,
                            kind="default",
                            image_name=match.group(1),
                            store_state=freeze_mapping(state),
                        )
                    )
            continue

        screen_call = _CALL_SCREEN_RE.match(line)
        if screen_call is not None:
            facts.append(
                ScriptFact(
                    script=script,
                    line=line_number,
                    kind="call_screen",
                    image_name=screen_call.group("name"),
                    store_state=freeze_mapping(state),
                    diagnostics=("static_screen_statement",),
                )
            )
            continue

        visual = _VISUAL_RE.match(line)
        if visual is None:
            continue
        fact = _statement_fact(
            script,
            line_number,
            visual.group("kind").casefold(),
            visual.group("rest"),
            freeze_mapping(state),
        )
        if fact is not None:
            facts.append(fact)
    return tuple(facts)


def _scan_python(text: str, script: str) -> tuple[ScriptFact, ...]:
    """Scan a ``_ren.py`` module for literal assignments and screen calls."""

    try:
        tree = ast.parse(text, filename=script)
    except (SyntaxError, ValueError):
        return ()
    facts: list[ScriptFact] = []
    state: dict[str, JsonValue] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value_node = node.value
            if value_node is None:
                continue
            try:
                literal = ast.literal_eval(value_node)
            except (ValueError, SyntaxError, MemoryError, RecursionError):
                continue
            if literal is None or not isinstance(literal, (str, int, float, bool)):
                continue
            for target in targets:
                if isinstance(target, ast.Name):
                    state[target.id] = literal
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        if not isinstance(function, ast.Attribute):
            continue
        if function.attr.casefold() not in {"show_screen", "call_screen"}:
            continue
        if not node.args or not isinstance(node.args[0], ast.Constant):
            continue
        name = node.args[0].value
        if not isinstance(name, str):
            continue
        facts.append(
            ScriptFact(
                script=script,
                line=getattr(node, "lineno", 0),
                kind="show_screen",
                image_name=name,
                store_state=freeze_mapping(state),
                diagnostics=("static_screen_statement",),
            )
        )
    return tuple(facts)


def condition_values(text: str, script: str) -> tuple[ConditionValue, ...]:
    """Collect bounded literal comparisons used by conditions."""

    del script
    result: list[ConditionValue] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        for match in _CONDITION_RE.finditer(_strip_comment(raw_line)):
            value = _literal(match.group("value"))
            if value is None:
                continue
            variable = match.group(1)
            operator = match.group("operator")
            key = f"{variable}:{operator}:{type(value).__name__}:{value!r}"
            if key in seen:
                continue
            seen.add(key)
            result.append(
                ConditionValue(variable=variable, value=value, operator=operator)
            )
    return tuple(result)


def _split_conjuncts(text: str) -> tuple[str, ...] | None:
    """Split one condition into its top-level ``and`` conjuncts.

    The split respects parentheses and quoted text, so a conjunction that
    cannot be taken apart safely is reported as unusable rather than
    guessed at.
    """

    parts: list[str] = []
    depth = 0
    quote: str | None = None
    current: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if quote is not None:
            current.append(char)
            if char == quote:
                quote = None
            index += 1
            continue
        if char in {'"', "'"}:
            quote = char
            current.append(char)
            index += 1
            continue
        if char == "(":
            depth += 1
            current.append(char)
            index += 1
            continue
        if char == ")":
            depth -= 1
            if depth < 0:
                return None
            current.append(char)
            index += 1
            continue
        if depth == 0 and text.startswith("and", index):
            after = text[index + 3 : index + 4]
            if after and (after.isalnum() or after == "_"):
                current.append(char)
                index += 1
                continue
            parts.append("".join(current))
            current = []
            index += 3
            continue
        current.append(char)
        index += 1
    if quote is not None or depth != 0:
        return None
    parts.append("".join(current))
    return tuple(part.strip() for part in parts if part.strip())


def _parse_comparison_chain(text: str) -> tuple[ConditionRequirement, ...] | None:
    """Parse one conjunct into the comparisons it asks the store to satisfy.

    Only a chain of comparisons between one identifier and literal values is
    understood.  Anything else is reported as unusable, because a candidate
    that guesses at a condition could prove the wrong visual state.
    """

    stripped = text.strip()
    if not stripped:
        return None
    tokens: list[tuple[str, str]] = []
    covered = 0
    for match in _CHAIN_TOKEN_RE.finditer(stripped):
        if stripped[covered : match.start()].strip():
            return None
        kind = "operand" if match.group("operand") is not None else "operator"
        tokens.append((kind, match.group(kind)))
        covered = match.end()
    if stripped[covered:].strip():
        return None
    if not tokens or tokens[0][0] != "operand":
        return None
    for index, (kind, _value) in enumerate(tokens):
        if (index % 2 == 0) != (kind == "operand"):
            return None
    operands = [value for kind, value in tokens if kind == "operand"]
    operators = [value for kind, value in tokens if kind == "operator"]
    if len(operands) != len(operators) + 1:
        return None
    requirements: list[ConditionRequirement] = []
    for index, operator in enumerate(operators):
        left = operands[index]
        right = operands[index + 1]
        left_is_variable = _IDENTIFIER_RE.match(left) is not None
        right_is_variable = _IDENTIFIER_RE.match(right) is not None
        if left_is_variable == right_is_variable:
            return None
        if left_is_variable:
            variable = left
            literal = right
            effective = operator
        else:
            variable = right
            literal = left
            effective = _FLIPPED_OPERATORS[operator]
        value = _literal(literal)
        if value is None:
            return None
        requirements.append(
            ConditionRequirement(variable=variable, operator=effective, value=value)
        )
    return tuple(requirements)


def parse_condition_requirements(text: str) -> tuple[ConditionRequirement, ...] | None:
    """Return the comparisons one condition arm asks the store to satisfy.

    A condition that mixes comparisons with anything else is reported as
    unusable, because the host may only propose a store state; it may never
    decide on its own that an arm is reachable.
    """

    conjuncts = _split_conjuncts(text)
    if conjuncts is None:
        return None
    requirements: list[ConditionRequirement] = []
    for conjunct in conjuncts:
        parsed = _parse_comparison_chain(conjunct)
        if parsed is None:
            return None
        requirements.extend(parsed)
    if not requirements:
        return None
    return tuple(requirements)


def _active_script_texts(
    active_scripts: tuple[str, ...],
    game_dir: Path,
) -> tuple[tuple[str, str], ...]:
    """Read the configured active scripts without following external paths."""

    root = game_dir.resolve()
    result: list[tuple[str, str]] = []
    for relative in active_scripts:
        normalized = relative.replace("\\", "/").strip()
        if not normalized.casefold().endswith(".rpy"):
            continue
        path = resolve_under_root(root, normalized, field_name="active script")
        try:
            result.append((normalized, path.read_text(encoding="utf-8")))
        except (OSError, UnicodeError):
            continue
    return tuple(result)


def _declared_path(line: str) -> str | None:
    """Return the literal asset path of one ``image`` declaration."""

    _, separator, tail = line.partition("=")
    if not separator:
        return None
    match = _LITERAL_PATH_RE.match(tail.strip())
    if match is None:
        return None
    quoted = match.group(1)
    return quoted if quoted is not None else match.group(2)


def scan_image_registry(
    active_scripts: tuple[str, ...],
    game_dir: Path,
) -> ImageRegistry:
    """Collect the image names, asset paths, and conditions of the scripts."""

    layered: set[str] = set()
    plain: set[str] = set()
    paths: dict[str, str] = {}
    conditions: dict[str, set[str]] = {}
    arms: dict[str, list[str]] = {}
    for _relative, text in _active_script_texts(active_scripts, game_dir):
        current: str | None = None
        for raw_line in text.splitlines():
            line = _strip_comment(raw_line).strip()
            if not line:
                continue
            layered_match = _LAYERED_DECL_RE.match(line)
            if layered_match is not None:
                name = " ".join(layered_match.group("name").split())
                if name:
                    layered.add(name)
                    conditions.setdefault(name, set())
                    arms.setdefault(name, [])
                current = name or None
                continue
            if not raw_line[:1].isspace():
                # A non-indented line ends the current layered-image block.
                current = None
                image_match = _IMAGE_DECL_RE.match(line)
                if image_match is not None:
                    name = image_match.group("name")
                    plain.add(name)
                    path = _declared_path(line)
                    if path is not None:
                        paths[name] = path
                continue
            if current is None:
                continue
            condition_match = _LAYERED_IF_RE.match(line)
            if condition_match is not None:
                condition = condition_match.group("condition").strip()
                conditions.setdefault(current, set()).update(
                    word
                    for word in _WORD_RE.findall(condition)
                    if word not in _CONDITION_KEYWORDS
                )
                arms.setdefault(current, []).append(condition)
    return ImageRegistry(
        layered=frozenset(layered),
        plain=frozenset(plain),
        paths=MappingProxyType(paths),
        conditions=MappingProxyType(
            {name: tuple(sorted(values)) for name, values in conditions.items()}
        ),
        arms=MappingProxyType(
            {name: tuple(values) for name, values in arms.items() if values}
        ),
    )


def scan_scripts(
    active_scripts: tuple[str, ...],
    game_dir: Path,
) -> tuple[tuple[ScriptFact, ...], tuple[ConditionValue, ...]]:
    """Scan configured active scripts without following any external paths."""

    facts: list[ScriptFact] = []
    conditions: list[ConditionValue] = []
    for relative, text in _active_script_texts(active_scripts, game_dir):
        facts.extend(_scan_rpy(text, relative))
        conditions.extend(condition_values(text, relative))
    facts.sort(key=lambda item: (item.script, item.line, item.kind, item.image_name))
    conditions.sort(key=lambda item: (item.variable, item.operator, str(item.value)))
    return tuple(facts), tuple(conditions)


__all__ = [
    "CandidateScope",
    "ConditionRequirement",
    "ConditionValue",
    "ImageRegistry",
    "ScriptFact",
    "compositor_for_image",
    "parse_condition_requirements",
    "scan_image_registry",
    "scan_scripts",
]
