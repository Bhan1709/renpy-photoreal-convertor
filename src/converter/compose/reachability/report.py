"""Read-only reachability summaries derived from a runtime manifest."""

from __future__ import annotations

from collections import Counter

from ...utility.immutability import JsonValue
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


__all__ = ["reachability_report"]
