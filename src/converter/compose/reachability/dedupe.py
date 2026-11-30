"""Deterministic candidate deduplication by resolved runtime state."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from ...utility.immutability import JsonValue
from ..runtime_manifest.schema import CandidateRecord, canonical_hash
from .candidates import make_candidate

_SIZE = re.compile(r"^proof_size:(\d+)x(\d+)$")
_STACK = re.compile(r"^proof_stack:([0-9a-f]+)$")
_PIXEL = re.compile(r"^pixel_hash:([0-9a-f]+)$")
_TRANSFORM = re.compile(r"^transform_stack:([0-9a-f]+)$")
_PLACEMENT = re.compile(r"^placement_stack:([0-9a-f]+)$")
_UNRESOLVED_PREFIXES = (
    "unsupported",
    "dynamic",
    "condition_evaluation",
    "duplicate_failed",
    "screen_oracle_unavailable",
    "runtime_unresolved",
)


def _diagnostic_value(diagnostics: Sequence[str], pattern: re.Pattern[str]) -> str:
    for item in diagnostics:
        match = pattern.match(item)
        if match is not None:
            return match.group(1)
    return ""


def _dedupe_key(candidate: CandidateRecord) -> tuple[object, ...]:
    """Return the resolved state that decides whether two candidates are equal."""

    diagnostics = tuple(sorted(set(candidate.diagnostics)))
    unresolved = tuple(
        item
        for item in diagnostics
        if item.startswith(_UNRESOLVED_PREFIXES)
        or item.startswith(("at:", "layer:", "transition:", "static_transform"))
    )
    return (
        candidate.compositor,
        candidate.image_name or "",
        tuple(candidate.attributes),
        canonical_hash(dict(candidate.store_projection)),
        _diagnostic_value(diagnostics, _STACK),
        _diagnostic_value(diagnostics, _TRANSFORM),
        _diagnostic_value(diagnostics, _PLACEMENT),
        _diagnostic_value(diagnostics, _SIZE),
        _diagnostic_value(diagnostics, _PIXEL),
        "condition_switch_resolved" in diagnostics,
        unresolved,
    )


def _rank(candidate: CandidateRecord) -> tuple[int, int, str]:
    """Prefer the proven candidate, then the candidate with a proof reference."""

    return (
        1 if candidate.proven else 0,
        1 if candidate.proof_id else 0,
        candidate.candidate_id,
    )


def dedupe_candidates(
    candidates: Sequence[CandidateRecord],
) -> tuple[CandidateRecord, ...]:
    """Collapse candidates that resolve to the same final runtime state.

    Statement identity and image name alone are not enough: the source stack,
    transform identity, resolved placement, output size, decoded pixel hash,
    and store projection all participate in the key.  Evidence from merged
    statements is preserved in diagnostics rather than discarded.
    """

    groups: dict[tuple[object, ...], list[CandidateRecord]] = {}
    for candidate in candidates:
        groups.setdefault(_dedupe_key(candidate), []).append(candidate)

    result: list[CandidateRecord] = []
    for key in sorted(groups, key=lambda item: tuple(repr(part) for part in item)):
        group = groups[key]
        best = min(group, key=_rank)
        sources = tuple(sorted({item.source for item in group if item.source}))
        proof_ids = tuple(
            dict.fromkeys(item.proof_id for item in group if item.proof_id)
        )
        diagnostics: set[str] = set()
        for item in group:
            diagnostics.update(item.diagnostics)
        if len(group) > 1:
            diagnostics.add(f"deduplicated_from:{len(group)}")
        projection: Mapping[str, JsonValue] = best.store_projection
        for item in group:
            if len(item.store_projection) > len(projection):
                projection = item.store_projection
        result.append(
            make_candidate(
                source=sources[0] if sources else best.source,
                compositor=best.compositor,
                image_name=best.image_name,
                attributes=best.attributes,
                store_projection=projection,
                proof_id=proof_ids[0] if proof_ids else None,
                proven=any(item.proven for item in group),
                diagnostics=tuple(sorted(diagnostics)),
            )
        )
    return tuple(result)


__all__ = ["dedupe_candidates"]
