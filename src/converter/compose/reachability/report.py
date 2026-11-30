"""Read-only reachability summaries derived from a runtime manifest."""

from __future__ import annotations

from collections import Counter

from ...utility.immutability import JsonValue
from ..render.guards import normalize_source_path
from ..runtime_manifest.schema import RuntimeManifest


def reachability_report(manifest: RuntimeManifest) -> dict[str, JsonValue]:
    """Summarize proven, unproven, and observed candidate states."""

    proven = tuple(candidate for candidate in manifest.candidates if candidate.proven)
    unproven = tuple(candidate for candidate in manifest.candidates if not candidate.proven)
    by_source = Counter(candidate.source.rsplit(":", 1)[0] for candidate in manifest.candidates)
    by_compositor = Counter(candidate.compositor for candidate in manifest.candidates)
    diagnostics = Counter(
        diagnostic
        for candidate in manifest.candidates
        for diagnostic in candidate.diagnostics
    )
    return {
        "candidate_count": len(manifest.candidates),
        "proven_candidate_count": len(proven),
        "unproven_candidate_count": len(unproven),
        "proof_count": len(manifest.proofs),
        "usage_count": len(manifest.usages),
        "sources": dict(sorted(by_source.items())),
        "compositors": dict(sorted(by_compositor.items())),
        "candidate_diagnostics": dict(sorted(diagnostics.items())),
        "unproven_candidate_ids": tuple(candidate.candidate_id for candidate in unproven),
    }


def layer_reuse_report(manifest: RuntimeManifest) -> dict[str, JsonValue]:
    """Report candidate states per unique runtime-selected layer source."""

    candidate_ids = {candidate.candidate_id for candidate in manifest.candidates}
    sources: set[str] = set()
    states_with_sources: set[str] = set()
    for proof in manifest.proofs:
        if proof.candidate_id not in candidate_ids:
            continue
        proof_sources: list[str] = []
        for source in proof.selected_sources:
            if not source:
                continue
            try:
                normalized = normalize_source_path(source)
            except ValueError:
                continue
            proof_sources.append(normalized)
        if proof_sources:
            states_with_sources.add(proof.candidate_id)
            sources.update(proof_sources)

    states = len(manifest.candidates)
    unique_sources = len(sources)
    multiplier: float | None = states / unique_sources if unique_sources else None
    advisories: list[str] = []
    if not unique_sources:
        advisories.append("restyle_multiplier_unavailable:no_layer_sources")
    elif len(states_with_sources) < states:
        advisories.append(
            f"restyle_multiplier_partial:{len(states_with_sources)}/{states}"
        )
    return {
        "states": states,
        "states_with_sources": len(states_with_sources),
        "unique_layer_sources": unique_sources,
        "multiplier": multiplier,
        "advisories": tuple(advisories),
    }


__all__ = ["layer_reuse_report", "reachability_report"]
