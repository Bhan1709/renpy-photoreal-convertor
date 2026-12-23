"""Versioned NDJSON protocol for the explorer vertical slice.

The engine worker appends one JSON record per line to a shard file (plan §12.1:
append-only NDJSON for the live worker → host event stream). This module owns:

- reading shards tolerantly (a crash mid-line salvages everything before it),
- strict per-type schema validation with collected problems (never silently
  dropped records),
- witness (de)normalization shared by the capture and replay runs,
- the single coverage verdict for the slice and the final run summary.

Record types (every record carries ``type`` and ``protocol``):

- ``meta``            run lifecycle (started/done) with counts, timing, RSS
- ``route_event``     one dispatched canonical event group (capture + replay)
- ``scene_event``     actual master-layer open/change/close with ordered evidence
- ``say_event``       actual executed Say node, speaker, text, and source site
- ``decision``        execution observation at the interactUI decision
- ``child``           execution observation at the post-action child state
- ``checkpoint``      in-memory checkpoint evidence (freeze/dump + aux)
- ``visual_state``    ordered resolved components + focus + frame hash
- ``action``          the ONE verified screen action (hit-test + SDL events)
- ``witness``         the complete route witness (emitted by the capture run)
- ``restore_verify``  exact-restore comparison at the decision checkpoint
- ``replay_obs``      replay-run observations at the decision/child
- ``coverage``        frontier status emitted by the engine run
- ``error``           contained engine-side failures
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from .models import (
    DECLARED_ACTIONS,
    PROTOCOL_VERSION,
    SLICE_SCOPE,
    EventGroup,
    Situation,
    VisualObservation,
    Witness,
    diff_exec,
    diff_visual,
    known_divergences,
    unexpected_divergences,
)

# record type -> keys that MUST be present (value presence is checked lightly;
# typed parsing happens in the dedicated normalizers).
REQUIRED_FIELDS: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "meta": ("event",),
    "route_event": ("ordinal", "kind", "guard", "events"),
    "scene_event": ("kind", "order", "components"),
    "say_event": ("order", "speaker", "text", "site"),
    "decision": ("exec", "situation"),
    "child": ("exec", "situation"),
    "checkpoint": ("n", "bytes", "at"),
    "visual_state": ("at", "components", "focus"),
    "action": ("ordinal", "screen", "action", "hittest"),
    "witness": ("model_id", "route", "actions", "groups", "decision_guard", "child_guard"),
    "restore_verify": ("target", "exec_diffs", "visual_diffs", "exec_equal", "visual_equal"),
    "replay_obs": ("at", "exec", "visual"),
    "coverage": ("scope", "complete", "game_coverage", "slice_frontier"),
    "error": ("where", "error"),
})

META_EVENTS = ("started", "done")
VISUAL_AT = ("decision", "child")


class ProtocolError(ValueError):
    """Raised when a record cannot be normalized (strict paths only)."""


@dataclass(frozen=True)
class ShardProblems:
    """Everything the reader had to reject, kept for the run report."""

    parse_errors: list[str] = field(default_factory=list)
    invalid_records: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:  # pragma: no cover - trivial
        return bool(self.parse_errors or self.invalid_records)

    def to_json(self) -> dict[str, Any]:
        return {
            "parse_errors": self.parse_errors,
            "invalid_records": self.invalid_records,
        }


def read_records(path: Path) -> tuple[list[dict[str, Any]], ShardProblems]:
    """Read a worker NDJSON shard.

    Malformed lines and records that fail the schema are collected in
    :class:`ShardProblems` rather than dropped silently (plan §4.2: no
    unexplained omissions).
    """
    problems = ShardProblems()
    records: list[dict[str, Any]] = []
    if not path.exists():
        problems.parse_errors.append(f"shard missing: {path}")
        return records, problems
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for lineno, line in enumerate(fh, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            if not stripped.startswith("{"):
                problems.parse_errors.append(f"line {lineno}: not JSON object text")
                continue
            try:
                rec = json.loads(stripped)
            except json.JSONDecodeError as exc:
                problems.parse_errors.append(f"line {lineno}: {exc}")
                continue
            if not isinstance(rec, dict):
                problems.parse_errors.append(f"line {lineno}: record is not an object")
                continue
            invalid = validate_record(rec)
            if invalid:
                problems.invalid_records.append(f"line {lineno}: {invalid}")
                continue
            version = rec.get("protocol")
            if version is not None and version != PROTOCOL_VERSION:
                problems.invalid_records.append(
                    f"line {lineno}: protocol {version!r} != {PROTOCOL_VERSION!r}"
                )
                continue
            records.append(rec)
    return records, problems


def validate_record(rec: dict[str, Any]) -> str | None:
    """Return an error string when the record violates the wire schema."""
    rtype = rec.get("type")
    if isinstance(rtype, str) and rtype.startswith("debug_"):
        # Optional diagnostics do not change semantic evidence. They are not
        # part of the versioned state protocol and must not invalidate a run.
        return None
    if not isinstance(rtype, str) or rtype not in REQUIRED_FIELDS:
        return f"unknown record type: {rtype!r}"
    for key in REQUIRED_FIELDS[rtype]:
        if key not in rec:
            return f"{rtype} missing required field {key!r}"
    if rtype == "meta":
        if rec.get("event") not in META_EVENTS:
            return f"meta event must be one of {META_EVENTS}"
        if rec.get("event") == "started":
            for key in ("mode", "seed", "model_id"):
                if key not in rec:
                    return f"meta started missing {key!r}"
        else:
            for key in ("reason", "counts"):
                if key not in rec:
                    return f"meta done missing {key!r}"
    if rtype == "scene_event":
        if rec.get("kind") not in ("scene-open", "scene-change", "scene-close"):
            return "scene_event kind must be open/change/close"
        if not isinstance(rec.get("order"), int) or not isinstance(rec.get("components"), list):
            return "scene_event order/components must be int/list"
    if rtype == "say_event" and not isinstance(rec.get("order"), int):
        return "say_event order must be an int"
    if rtype == "visual_state":
        if rec.get("at") not in VISUAL_AT:
            return f"visual_state at must be one of {VISUAL_AT}"
        comps = rec.get("components")
        if not isinstance(comps, list) or not comps:
            return "visual_state components must be a non-empty list"
    if rtype == "replay_obs":
        if rec.get("at") not in VISUAL_AT:
            return f"replay_obs at must be one of {VISUAL_AT}"
        visual = rec.get("visual")
        if (
            not isinstance(visual, dict)
            or not isinstance(visual.get("components"), list)
            or not visual.get("components")
        ):
            return "replay_obs visual.components must be a non-empty list"
    if rtype == "checkpoint" and not isinstance(rec.get("bytes"), int):
        return "checkpoint bytes must be an int"
    return None


# ---------------------------------------------------------------------------
# Typed normalizers
# ---------------------------------------------------------------------------


def normalize_visual_state(rec: dict[str, Any]) -> VisualObservation:
    """Strictly normalize a ``visual_state`` record (raises ProtocolError)."""
    try:
        return VisualObservation.from_json(rec)
    except ValueError as exc:
        raise ProtocolError(f"visual_state: {exc}") from exc


def normalize_witness(rec: dict[str, Any]) -> Witness:
    """Strictly normalize a ``witness`` record (raises ProtocolError)."""
    try:
        return Witness.from_json(rec)
    except ValueError as exc:
        raise ProtocolError(f"witness: {exc}") from exc


def normalize_situation(payload: Any) -> Situation:
    try:
        return Situation.from_json(payload)
    except ValueError as exc:
        raise ProtocolError(f"situation: {exc}") from exc


def normalize_event_groups(payload: Any) -> tuple[EventGroup, ...]:
    if not isinstance(payload, list):
        raise ProtocolError("event groups must be a list")
    try:
        return tuple(EventGroup.from_json(g) for g in payload)
    except ValueError as exc:
        raise ProtocolError(f"event groups: {exc}") from exc


# ---------------------------------------------------------------------------
# Shard accessors
# ---------------------------------------------------------------------------


def meta_event(records: list[dict[str, Any]], event: str) -> dict[str, Any] | None:
    for rec in records:
        if rec.get("type") == "meta" and rec.get("event") == event:
            return rec
    return None


def records_of_type(records: list[dict[str, Any]], rtype: str) -> list[dict[str, Any]]:
    return [rec for rec in records if rec.get("type") == rtype]


def first_of_type(records: list[dict[str, Any]], rtype: str) -> dict[str, Any] | None:
    for rec in records:
        if rec.get("type") == rtype:
            return rec
    return None


def capture_visuals(records: list[dict[str, Any]]) -> dict[str, VisualObservation]:
    """Typed visual references from a capture shard, keyed decision/child."""
    out: dict[str, VisualObservation] = {}
    for rec in records_of_type(records, "visual_state"):
        try:
            obs = normalize_visual_state(rec)
        except ProtocolError:
            continue
        out[obs.at] = obs
    return out


def capture_execs(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Execution observations from a capture shard, keyed decision/child."""
    out: dict[str, dict[str, Any]] = {}
    for rtype in ("decision", "child"):
        rec = first_of_type(records, rtype)
        if rec is not None:
            out[rtype] = rec.get("exec") or {}
    return out


# ---------------------------------------------------------------------------
# Coverage + summary
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CaptureVerdict:
    """Host-side validation result for the capture run."""

    ok: bool
    reasons: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ReplayVerdict:
    """Host-side validation + comparison result for the replay run."""

    ok: bool
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    decision_hard_diffs: list[str] = field(default_factory=list)
    child_hard_diffs: list[str] = field(default_factory=list)
    decision_soft_diffs: list[str] = field(default_factory=list)
    child_soft_diffs: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SliceCoverage:
    """The single complete/partial verdict for the slice (plan §4.2)."""

    complete: bool
    reasons: list[str]
    slice_frontier: dict[str, Any]
    game_coverage: str = "not-claimed"
    scope: str = SLICE_SCOPE

    def to_json(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "complete": self.complete,
            "complete_definition": (
                "declared vertical-slice frontier exhausted AND every exported "
                "route witness replayed to identical execution/visual keys; "
                "NOT full-game coverage"
            ),
            "game_coverage": self.game_coverage,
            "slice_frontier": self.slice_frontier,
            "reasons": self.reasons,
        }


def validate_capture(records: list[dict[str, Any]], problems: ShardProblems) -> CaptureVerdict:
    """Validate one capture run's records against the slice contract."""
    reasons: list[str] = []
    started = meta_event(records, "started")
    done = meta_event(records, "done")
    if started is None:
        reasons.append("capture never started (no started meta)")
        return CaptureVerdict(ok=False, reasons=reasons)
    if started.get("mode") != "capture":
        reasons.append(f"capture started with mode={started.get('mode')!r}")
    if done is None:
        reasons.append("capture never reported done (crash/timeout)")
        return CaptureVerdict(ok=False, reasons=reasons)
    if done.get("reason") != "slice-complete":
        reasons.append(f"capture ended early: reason={done.get('reason')!r}")

    if problems:
        if problems.parse_errors:
            reasons.append(f"{len(problems.parse_errors)} shard parse errors")
        if problems.invalid_records:
            reasons.append(f"{len(problems.invalid_records)} schema-invalid records")

    decisions = records_of_type(records, "decision")
    if len(decisions) != 1:
        reasons.append(f"expected exactly 1 decision record, found {len(decisions)}")

    checkpoints = records_of_type(records, "checkpoint")
    if len(checkpoints) != 1 or checkpoints[0].get("at") != "decision":
        reasons.append(
            f"expected exactly 1 checkpoint at the decision, found "
            f"{len(checkpoints)} (at={[c.get('at') for c in checkpoints]})"
        )
    elif not checkpoints[0].get("bytes"):
        reasons.append("checkpoint has zero bytes")

    visuals = records_of_type(records, "visual_state")
    ats = sorted({str(v.get("at")) for v in visuals})
    if ats != ["child", "decision"]:
        reasons.append(f"expected visual states for decision+child, found {ats}")
    for vis in visuals:
        try:
            obs = normalize_visual_state(vis)
        except ProtocolError as exc:
            reasons.append(f"visual_state invalid: {exc}")
            continue
        if obs.at == "decision" and not obs.focus:
            reasons.append("decision visual state has no focus entries")

    actions = records_of_type(records, "action")
    if len(actions) != 1:
        reasons.append(f"expected exactly 1 executed screen action, found {len(actions)}")
    else:
        hittest = actions[0].get("hittest") or {}
        if not hittest.get("verified"):
            reasons.append("the screen action was not verified by focus_at_point")
        if actions[0].get("driver") not in ("sdl", "renpy.run+sdl"):
            reasons.append(
                f"screen action driver {actions[0].get('driver')!r} is unsupported; "
                "expected SDL or the differential-tested renpy.run+sdl fast path"
            )

    restores = records_of_type(records, "restore_verify")
    if len(restores) != 1:
        reasons.append(f"expected exactly 1 restore verification, found {len(restores)}")
    else:
        if not restores[0].get("exec_equal"):
            reasons.append("restored execution state diverged from the checkpoint")
        if not restores[0].get("visual_equal"):
            reasons.append("restored visual state diverged from the checkpoint")

    witness_recs = records_of_type(records, "witness")
    if len(witness_recs) != 1:
        reasons.append(f"expected exactly 1 witness record, found {len(witness_recs)}")
    else:
        try:
            witness = normalize_witness(witness_recs[0])
        except ProtocolError as exc:
            reasons.append(f"witness invalid: {exc}")
        else:
            kinds = [g.kind for g in witness.groups]
            if kinds.count("decision_action") != 1:
                reasons.append("witness lacks exactly one decision_action group")
            if "input_enter" not in kinds:
                reasons.append("witness lacks the canonical input_enter step")
            if kinds.count("advance") < 1:
                reasons.append("witness lacks canonical advance steps")

    errors = records_of_type(records, "error")
    if errors:
        reasons.append(f"{len(errors)} engine errors recorded")

    cov = first_of_type(records, "coverage")
    if cov is None:
        reasons.append("capture emitted no coverage record")
    elif cov.get("complete") is True and not cov.get("replay_verified"):
        reasons.append(
            "capture coverage claimed complete before witness replay verification"
        )

    return CaptureVerdict(ok=not reasons, reasons=reasons)


def _compare_replay_obs(
    replay_recs: list[dict[str, Any]],
    capture_visuals: dict[str, VisualObservation],
    capture_execs: dict[str, dict[str, Any]],
    at: str,
) -> tuple[list[str], list[str], list[str], VisualObservation | None]:
    """Compare one replay observation against the capture reference."""
    hard: list[str] = []
    soft: list[str] = []
    notes: list[str] = []
    obs: VisualObservation | None = None
    matching = [r for r in replay_recs if r.get("at") == at]
    if len(matching) != 1:
        return [f"expected exactly 1 replay_obs at {at}, found {len(matching)}"], soft, notes, None
    rec = matching[0]
    try:
        obs = normalize_visual_state({**rec["visual"], "at": at})
    except ProtocolError as exc:
        return [f"replay visual at {at} invalid: {exc}"], soft, notes, None
    cap_vis = capture_visuals.get(at)
    if cap_vis is None:
        return [f"no capture visual reference at {at}"], soft, notes, obs
    vdiff = diff_visual(cap_vis, obs)
    hard.extend(vdiff.hard)
    soft.extend(vdiff.soft)
    notes.extend(vdiff.notes)
    cap_exec = capture_execs.get(at)
    rep_exec = rec.get("exec")
    if cap_exec is None or not isinstance(rep_exec, dict):
        hard.append(f"missing execution observation at {at}")
    else:
        exec_diffs = diff_exec(cap_exec, rep_exec, f"exec.{at}")
        hard.extend(unexpected_divergences(exec_diffs))
        known = known_divergences(exec_diffs)
        if known:
            notes.append(f"{at}: documented restore-mechanics diffs: {known}")
    return hard, soft, notes, obs


def validate_replay(
    records: list[dict[str, Any]],
    problems: ShardProblems,
    witness: Witness,
    capture_visuals: dict[str, VisualObservation],
    capture_execs: dict[str, dict[str, Any]],
    capture_groups: tuple[EventGroup, ...],
) -> ReplayVerdict:
    """Validate the replay run and compare keys against the capture run."""
    reasons: list[str] = []
    started = meta_event(records, "started")
    done = meta_event(records, "done")
    if started is None:
        reasons.append("replay never started (no started meta)")
        return ReplayVerdict(ok=False, reasons=reasons)
    if started.get("mode") != "replay":
        reasons.append(f"replay started with mode={started.get('mode')!r}")
    if started.get("model_id") != witness.model_id:
        reasons.append("replay model_id differs from the witness model")
    if started.get("seed") != witness.seed:
        reasons.append("replay seed differs from the witness seed")
    if done is None:
        reasons.append("replay never reported done (crash/timeout)")
        return ReplayVerdict(ok=False, reasons=reasons)
    if done.get("reason") != "replay-complete":
        reasons.append(f"replay ended early: reason={done.get('reason')!r}")

    if problems and problems.parse_errors:
        reasons.append(f"{len(problems.parse_errors)} shard parse errors")
    if problems and problems.invalid_records:
        reasons.append(f"{len(problems.invalid_records)} schema-invalid records")

    replay_events = records_of_type(records, "route_event")
    if len(replay_events) != len(witness.groups):
        reasons.append(
            f"replay dispatched {len(replay_events)} event groups, "
            f"witness has {len(witness.groups)}"
        )
    else:
        replay_groups: list[EventGroup] = []
        for rec in replay_events:
            try:
                replay_groups.append(EventGroup.from_json(rec.get("group")))
            except ValueError as exc:
                reasons.append(f"replay route_event group invalid: {exc}")
                break
        if len(replay_groups) == len(witness.groups):
            for cap_g, rep_g in zip(capture_groups, replay_groups):
                if cap_g.kind != rep_g.kind or cap_g.guard.to_json() != rep_g.guard.to_json():
                    reasons.append(
                        f"replay event {rep_g.ordinal} diverged: "
                        f"capture {cap_g.kind}@{cap_g.guard.node} vs replay "
                        f"{rep_g.kind}@{rep_g.guard.node}"
                    )
                    break
                if [e.to_json() for e in cap_g.events] != [e.to_json() for e in rep_g.events]:
                    reasons.append(
                        f"replay event {rep_g.ordinal} carried different SDL events"
                    )
                    break

    decision_hard, decision_soft, decision_notes, _ = _compare_replay_obs(
        records_of_type(records, "replay_obs"),
        capture_visuals,
        capture_execs,
        "decision",
    )
    child_hard, child_soft, child_notes, _ = _compare_replay_obs(
        records_of_type(records, "replay_obs"),
        capture_visuals,
        capture_execs,
        "child",
    )
    notes = decision_notes + child_notes

    errors = records_of_type(records, "error")
    if errors:
        reasons.append(f"{len(errors)} engine errors recorded")

    return ReplayVerdict(
        ok=not reasons and not decision_hard and not child_hard,
        reasons=reasons,
        notes=notes,
        decision_hard_diffs=decision_hard,
        child_hard_diffs=child_hard,
        decision_soft_diffs=decision_soft,
        child_soft_diffs=child_soft,
    )


def compute_coverage(
    capture: CaptureVerdict,
    replay: ReplayVerdict,
    *,
    actions_executed: int,
) -> SliceCoverage:
    """One verdict for the whole slice.

    ``complete`` is true only when the declared frontier (route + ONE verified
    action) is exhausted AND the witness replay reproduced identical
    execution/visual keys. Full-game coverage is never claimed.
    """
    reasons: list[str] = []
    frontier_exhausted = actions_executed >= DECLARED_ACTIONS and capture.ok
    if not frontier_exhausted:
        reasons.append("declared slice frontier not exhausted")
    reasons.extend(capture.reasons)
    reasons.extend(replay.reasons)
    complete = frontier_exhausted and replay.ok
    if not complete and not reasons:
        reasons.append("witness replay not verified")
    return SliceCoverage(
        complete=complete,
        reasons=reasons,
        slice_frontier={
            "declared_actions": DECLARED_ACTIONS,
            "executed_verified_actions": actions_executed,
            "exhausted": frontier_exhausted,
            "replay_verified": replay.ok,
        },
    )


def build_summary(
    *,
    coverage: SliceCoverage,
    capture: CaptureVerdict,
    replay: ReplayVerdict,
    capture_records: list[dict[str, Any]],
    replay_records: list[dict[str, Any]],
    capture_problems: ShardProblems,
    replay_problems: ShardProblems,
    witness_payload: dict[str, Any] | None,
    measurements: dict[str, Any],
) -> dict[str, Any]:
    """Final versioned run summary written by the host runner."""
    cap_done = meta_event(capture_records, "done") or {}
    rep_done = meta_event(replay_records, "done") or {}
    witness_path = measurements.get("witness_path")
    return {
        "protocol_version": PROTOCOL_VERSION,
        "scope": SLICE_SCOPE,
        "phase": "2-vertical-slice",
        "complete": coverage.complete,
        "coverage": coverage.to_json(),
        "witness_replay": {
            "witness_path": witness_path,
            "verified": replay.ok,
            "decision_hard_diffs": replay.decision_hard_diffs[:20],
            "child_hard_diffs": replay.child_hard_diffs[:20],
            "decision_soft_diffs": replay.decision_soft_diffs[:20],
            "child_soft_diffs": replay.child_soft_diffs[:20],
        },
        "capture": {
            "ok": capture.ok,
            "reasons": capture.reasons,
            "done_reason": cap_done.get("reason"),
            "counts": cap_done.get("counts", {}),
            "timing": cap_done.get("timing", {}),
            "rss": cap_done.get("rss", {}),
            "shard_problems": capture_problems.to_json(),
        },
        "replay": {
            "ok": replay.ok,
            "reasons": replay.reasons,
            "done_reason": rep_done.get("reason"),
            "counts": rep_done.get("counts", {}),
            "timing": rep_done.get("timing", {}),
            "rss": rep_done.get("rss", {}),
            "shard_problems": replay_problems.to_json(),
        },
        "measurements": measurements,
        "limitations": [
            "single route; not a coverage claim for the game",
            (
                "continuous ATL animations are covered by the declared "
                "representative-animation policy (absolute placement + frame "
                "hash informational)"
            ),
            (
                "widget-cache identity and custom displayable decomposition "
                "remain Phase 3 work"
            ),
        ],
    }
