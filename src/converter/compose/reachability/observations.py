"""Merge runtime-observed states into the proposed candidate set."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from ...utility.immutability import JsonValue, freeze_mapping
from ..runtime_manifest.schema import CandidateRecord, UsageRecord
from .candidates import make_candidate
from .cfg import CandidateScope
from .dedupe import dedupe_candidates

_MAX_PROJECTION_KEYS = 64
_SKIP_STORE_KEYS = frozenset(
    {
        "builtins",
        "context",
        "game",
        "interface",
        "persistent",
        "renpy",
        "screens",
        "store",
        "sys",
    }
)


def _scalar(value: object) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _observable(value: object) -> bool:
    if _scalar(value):
        return True
    if isinstance(value, (list, tuple)):
        return len(value) <= 32 and all(_observable(item) for item in value)
    if isinstance(value, Mapping):
        return len(value) <= 16 and all(
            isinstance(key, str) and _observable(item) for key, item in value.items()
        )
    return False


def observable_projection(store: Mapping[str, JsonValue]) -> Mapping[str, JsonValue]:
    """Return a bounded, reproducible subset of a runtime store snapshot."""

    selected: dict[str, JsonValue] = {}
    for key in sorted(store):
        if len(selected) >= _MAX_PROJECTION_KEYS:
            break
        if not key or key.startswith("_") or key.casefold() in _SKIP_STORE_KEYS:
            continue
        value = store[key]
        if not _observable(value):
            continue
        selected[key] = value
    return freeze_mapping(selected)


def _metadata_diagnostics(usage: UsageRecord) -> tuple[str, ...]:
    raw = usage.metadata.get("diagnostics", ())
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(item for item in raw if isinstance(item, str))


def _usage_in_scope(usage: UsageRecord, scope: CandidateScope) -> bool:
    """Return whether one runtime usage is inside the configured scope.

    Observations are a proposal channel, not an exemption: a screen or a
    character sprite must satisfy the same scope rules as a static candidate.
    """

    if usage.compositor == "screen":
        return False
    if usage.compositor == "layeredimage":
        return scope.include_layered
    name = (usage.image_name or usage.tag or "").lower().replace("\\", "/")
    paths = usage.metadata.get("asset_paths", ())
    if not isinstance(paths, (list, tuple)):
        paths = ()
    candidates = [name]
    candidates.extend(
        item.lower().replace("\\", "/") for item in paths if isinstance(item, str)
    )
    return any(
        candidate.startswith(prefix)
        for candidate in candidates
        for prefix in scope.background_prefixes
    )


def _usage_candidate(usage: UsageRecord) -> CandidateRecord:
    image_name = usage.image_name or usage.tag
    if usage.compositor == "screen":
        screen_name = usage.metadata.get("screen_name")
        if isinstance(screen_name, str) and screen_name:
            image_name = screen_name
    source = (
        f"{usage.script}:{usage.line}"
        if usage.script
        else f"runtime:{usage.statement_id}"
    )
    return make_candidate(
        source=source,
        compositor=usage.compositor,
        image_name=image_name,
        attributes=usage.attributes,
        store_projection=observable_projection(usage.store),
        proof_id=usage.proof_id,
        proven=usage.proof_id is not None,
        diagnostics=("runtime_observation", *_metadata_diagnostics(usage)),
    )


def merge_observations(
    candidates: Sequence[CandidateRecord],
    usages: Sequence[UsageRecord],
    scope: CandidateScope | None = None,
) -> tuple[CandidateRecord, ...]:
    """Merge static proposals with scoped runtime observations."""

    active_scope = scope or CandidateScope()
    combined = list(candidates)
    combined.extend(
        _usage_candidate(usage)
        for usage in usages
        if _usage_in_scope(usage, active_scope)
    )
    return dedupe_candidates(combined)


__all__ = ["merge_observations", "observable_projection"]
