"""Bounded candidate generation from static facts.

Static facts are propositions only.  A candidate becomes trustworthy solely
through the runtime probe's proof, never through this module.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TypeGuard, cast

from ...utility.immutability import JsonValue, freeze_mapping
from ..runtime_manifest.schema import CandidateRecord, Compositor, canonical_hash
from .cfg import (
    CandidateScope,
    ConditionRequirement,
    ConditionValue,
    ImageRegistry,
    ScriptFact,
    compositor_for_image,
    parse_condition_requirements,
    scan_image_registry,
    scan_scripts,
)

_MAX_PROJECTIONS_PER_STATEMENT = 8
_MAX_PROJECTIONS_PER_IMAGE = 64
_MAX_STORE_KEYS = 64
_SCREEN_FACTS = frozenset({"screen", "show_screen", "call_screen"})


def make_candidate(
    *,
    source: str,
    compositor: str,
    image_name: str | None,
    attributes: Sequence[str] = (),
    store_projection: Mapping[str, JsonValue] | None = None,
    proof_id: str | None = None,
    proven: bool = False,
    diagnostics: Sequence[str] = (),
) -> CandidateRecord:
    """Build one content-addressed candidate record."""

    projection = freeze_mapping({} if store_projection is None else store_projection)
    attribute_tuple = tuple(attributes)
    normalized_compositor = cast(Compositor, compositor)
    candidate_id = canonical_hash(
        {
            "source": source,
            "compositor": normalized_compositor,
            "image_name": image_name,
            "attributes": list(attribute_tuple),
            "store_projection": dict(projection),
            "proof_id": proof_id,
            "proven": proven,
            "diagnostics": sorted(set(diagnostics)),
        }
    )
    return CandidateRecord(
        candidate_id=candidate_id,
        source=source,
        compositor=normalized_compositor,
        image_name=image_name,
        attributes=attribute_tuple,
        store_projection=projection,
        proof_id=proof_id,
        proven=proven,
        diagnostics=tuple(sorted(set(diagnostics))),
    )


def _bounded_store(
    *sources: Mapping[str, JsonValue],
    limit: int = _MAX_STORE_KEYS,
) -> dict[str, JsonValue]:
    """Return a deterministic, bounded scalar store projection."""
    result: dict[str, JsonValue] = {}
    for source in sources:
        for key in sorted(source):
            if key in result:
                continue
            if len(result) >= limit:
                return result
            result[key] = source[key]
    return result


def _defaults(facts: Sequence[ScriptFact]) -> dict[str, JsonValue]:
    defaults = (dict(fact.store_state) for fact in facts if fact.kind == "default")
    return _bounded_store(*defaults)


def _projections(
    base: Mapping[str, JsonValue],
    conditions: Sequence[ConditionValue],
    budget: int,
) -> tuple[Mapping[str, JsonValue], ...]:
    """Return a small set of reproducible store projections."""

    result: list[Mapping[str, JsonValue]] = []
    seen: set[str] = set()

    def add(value: Mapping[str, JsonValue]) -> None:
        frozen = freeze_mapping(value)
        digest = canonical_hash(dict(frozen))
        if digest in seen:
            return
        seen.add(digest)
        result.append(frozen)

    add(base)
    for condition in conditions:
        if len(result) >= budget:
            break
        candidate = dict(base)
        candidate[condition.variable] = condition.value
        add(candidate)
    return tuple(result[:budget])


def _is_number(value: JsonValue) -> TypeGuard[int | float]:
    """Return whether one value is a plain number the host may shift by one."""

    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _satisfying_value(operator: str, value: JsonValue) -> JsonValue | None:
    """Return one literal that satisfies a comparison, when one is known."""

    if operator == "==":
        return value
    if operator == "!=":
        return value + 1 if _is_number(value) else None
    if operator in {">=", "<="}:
        return value
    if operator == ">":
        return value + 1 if _is_number(value) else None
    if operator == "<":
        return value - 1 if _is_number(value) else None
    return None


def _opposite_value(operator: str, value: JsonValue) -> JsonValue | None:
    """Return one literal that fails a comparison, when one is known."""

    if operator == "==":
        return None
    if operator == "!=":
        return value
    if operator == ">=":
        return value - 1 if _is_number(value) else None
    if operator == ">":
        return value if _is_number(value) else None
    if operator == "<=":
        return value + 1 if _is_number(value) else None
    if operator == "<":
        return value if _is_number(value) else None
    return None


def _condition_domains(
    conditions: Sequence[ConditionValue],
    variables: Sequence[str],
) -> dict[str, tuple[JsonValue, ...]]:
    """Return the literal values each condition variable takes in the scripts.

    A comparison contributes the literal itself, the value that satisfies it,
    and the value that fails it, so a candidate can reach both sides of the
    comparison.  Without that, a layered image guarded by a range condition
    would only ever be proved against the game's default state.
    """

    if not variables:
        return {}
    wanted = set(variables)
    domains: dict[str, list[JsonValue]] = {}
    seen: dict[str, set[str]] = {}
    for condition in conditions:
        if condition.variable not in wanted:
            continue
        values = [condition.value]
        satisfying = _satisfying_value(condition.operator, condition.value)
        if satisfying is not None:
            values.append(satisfying)
        opposite = _opposite_value(condition.operator, condition.value)
        if opposite is not None:
            values.append(opposite)
        known = seen.setdefault(condition.variable, set())
        for value in values:
            key = repr(value)
            if key in known:
                continue
            known.add(key)
            domains.setdefault(condition.variable, []).append(value)
    return {name: tuple(values) for name, values in domains.items()}


def _numeric_extreme(
    current: JsonValue | None,
    candidate: JsonValue,
    *,
    prefer_max: bool,
) -> JsonValue | None:
    """Return the tighter of two numeric bounds, keeping the first otherwise."""

    if not _is_number(candidate):
        return current
    if current is None or not _is_number(current):
        return candidate
    if prefer_max:
        return max(candidate, current)
    return min(candidate, current)


def _arm_values(
    requirements: Sequence[ConditionRequirement],
) -> dict[str, JsonValue] | None:
    """Return the store values that satisfy one condition arm.

    A variable is given the value that satisfies the most of its bounds: the
    highest lower bound, the lowest upper bound, or the literal an equality
    asks for.  The runtime still decides whether the arm is really reached.
    """

    lower: dict[str, JsonValue] = {}
    upper: dict[str, JsonValue] = {}
    equal: dict[str, JsonValue] = {}
    for requirement in requirements:
        satisfying = _satisfying_value(requirement.operator, requirement.value)
        if satisfying is None:
            continue
        if requirement.operator == "==":
            equal[requirement.variable] = satisfying
        elif requirement.operator in {">=", ">"}:
            lower[requirement.variable] = _numeric_extreme(
                lower.get(requirement.variable), satisfying, prefer_max=True
            )
        elif requirement.operator in {"<=", "<"}:
            upper[requirement.variable] = _numeric_extreme(
                upper.get(requirement.variable), satisfying, prefer_max=False
            )
    result: dict[str, JsonValue] = {}
    for variable in sorted(set(lower) | set(upper) | set(equal)):
        if variable in equal:
            result[variable] = equal[variable]
            continue
        low = lower.get(variable)
        high = upper.get(variable)
        if low is not None:
            # The highest lower bound is used first: it is the value that
            # satisfies the most requirements of the arm.
            result[variable] = low
        elif high is not None:
            result[variable] = high
        else:
            return None
    return result


def _image_projections(
    image_name: str,
    registry: ImageRegistry,
    conditions: Sequence[ConditionValue],
    defaults: Mapping[str, JsonValue],
    store_state: Mapping[str, JsonValue],
    budget: int,
) -> tuple[Mapping[str, JsonValue], ...]:
    """Return the store projections that can change one image's outcome.

    A layered image selects its layers through conditions on store variables.
    One projection is proposed per condition arm, because an arm is one
    visual outcome and an arm may need several variables to hold at once.
    The single-variable variations follow, so the other side of every
    comparison is reached as well.  The base projection carries the game's
    own default values, because the runtime probe installs those before it
    proves.
    """

    variables = registry.condition_variables(image_name)
    domains = _condition_domains(conditions, variables)
    base: dict[str, JsonValue] = {}
    for variable in variables:
        if variable in defaults:
            base[variable] = defaults[variable]
        elif variable in store_state:
            base[variable] = store_state[variable]
    frozen_base = freeze_mapping(base)
    result: list[Mapping[str, JsonValue]] = [frozen_base]
    seen: set[str] = {canonical_hash(dict(frozen_base))}

    def add(value: Mapping[str, JsonValue]) -> None:
        if len(result) >= budget:
            return
        frozen = freeze_mapping(value)
        digest = canonical_hash(dict(frozen))
        if digest in seen:
            return
        seen.add(digest)
        result.append(frozen)

    for arm in registry.condition_arms(image_name):
        requirements = parse_condition_requirements(arm)
        if requirements is None:
            continue
        values = _arm_values(requirements)
        if values is None:
            continue
        candidate = dict(frozen_base)
        candidate.update(values)
        add(candidate)
    for variable in sorted(domains):
        for value in domains[variable]:
            candidate = dict(frozen_base)
            candidate[variable] = value
            add(candidate)
    return tuple(result[:budget])


def _compositor(fact: ScriptFact, registry: ImageRegistry) -> str:
    if fact.kind in _SCREEN_FACTS:
        return "screen"
    return compositor_for_image(fact.image_name, registry)


def _asset_path(fact: ScriptFact, registry: ImageRegistry) -> str | None:
    """Return the asset path that one fact ultimately displays."""

    name = fact.image_name
    if "/" in name or "\\" in name:
        return name
    return registry.source_path(name)


def _in_scope(
    fact: ScriptFact,
    registry: ImageRegistry,
    scope: CandidateScope,
) -> bool:
    """Return whether one fact belongs to the configured composite scope."""

    if scope.include_layered and registry.kind(fact.image_name) == "layeredimage":
        return True
    path = _asset_path(fact, registry)
    if path is None:
        return False
    normalized = path.replace("\\", "/")
    return any(normalized.startswith(prefix) for prefix in scope.background_prefixes)


def collect_store_defaults(
    active_scripts: Sequence[str],
    game_dir: Path,
) -> dict[str, JsonValue]:
    """Return the literal ``default`` values declared by the active scripts.

    The runtime probe installs these before it inspects the image graph so a
    conditional layer can be resolved against the game's own initial state
    instead of an undefined name.  The host only proposes the values; the
    runtime keeps any value it has already established.
    """

    facts, _conditions = scan_scripts(tuple(active_scripts), Path(game_dir))
    defaults: dict[str, JsonValue] = {}
    for fact in facts:
        if fact.kind != "default":
            continue
        name = fact.image_name
        if not name or name not in fact.store_state:
            continue
        defaults[name] = fact.store_state[name]
    return defaults


def generate_candidates(
    active_scripts: Sequence[str],
    game_dir: Path,
    *,
    limit: int,
    scope: CandidateScope | None = None,
    max_projections_per_image: int = _MAX_PROJECTIONS_PER_IMAGE,
) -> tuple[CandidateRecord, ...]:
    """Generate at most *limit* deterministic candidates for runtime proof.

    Candidates are emitted image by image: the default state of every image
    comes first, then the states that vary one of the image's own condition
    variables.  A truncated run therefore still covers every image instead of
    only the first scripts in the active set.
    """

    if limit <= 0:
        return ()
    effective_scope = scope if scope is not None else CandidateScope()
    registry = scan_image_registry(tuple(active_scripts), Path(game_dir))
    facts, conditions = scan_scripts(tuple(active_scripts), Path(game_dir))
    visual_facts = tuple(
        fact
        for fact in facts
        if fact.kind != "default"
        and fact.image_name
        and fact.kind not in _SCREEN_FACTS
        and _in_scope(fact, registry, effective_scope)
    )
    if not visual_facts:
        return ()

    defaults = _defaults(facts)
    candidates: list[CandidateRecord] = []
    seen: set[str] = set()
    # One visual state is one candidate, no matter how many script locations
    # ask for it.  Grouping by image keeps the candidate count proportional to
    # the number of distinct outcomes instead of the number of statements.
    grouped: dict[tuple[str, tuple[str, ...]], ScriptFact] = {}
    for fact in visual_facts:
        grouped.setdefault((fact.image_name, fact.attributes), fact)
    # Candidates are emitted by depth: every image contributes its default
    # state first, then its first variant, then its second, and so on.  A
    # truncated run therefore stays broad instead of exhausting one image.
    by_depth: dict[int, list[CandidateRecord]] = {}
    for (image_name, attributes), fact in grouped.items():
        projections = _image_projections(
            image_name,
            registry,
            conditions,
            defaults,
            dict(fact.store_state),
            max(1, max_projections_per_image),
        )
        for depth, projection in enumerate(projections):
            candidate = make_candidate(
                source=f"{fact.script}:{fact.line}",
                compositor=_compositor(fact, registry),
                image_name=fact.image_name,
                attributes=fact.attributes,
                store_projection=projection,
                diagnostics=fact.diagnostics,
            )
            if candidate.candidate_id in seen:
                continue
            seen.add(candidate.candidate_id)
            by_depth.setdefault(depth, []).append(candidate)
    for depth in sorted(by_depth):
        for candidate in by_depth[depth]:
            candidates.append(candidate)
            if len(candidates) >= limit:
                break
        if len(candidates) >= limit:
            break
    return tuple(candidates)


__all__ = ["collect_store_defaults", "generate_candidates", "make_candidate"]
