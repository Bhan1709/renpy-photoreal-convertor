"""Phase-2 explorer vertical slice tests (plan.md §7 Phase 2).

Scope: ONE real route on the staged game — natural ``start`` label to the
first ``call screen interactUI`` decision — plus ONE verified screen action.

Fast host tests (always on) cover the versioned NDJSON protocol, typed
record/schema normalization, the witness format, visual/execution key
comparison semantics (including the declared animation-time policy), and the
single coverage verdict (``complete`` only when the declared slice frontier is
exhausted AND the witness replayed; full-game coverage is never claimed).

The engine-backed test is opt-in because it launches the real engine (a
window opens for the duration; the staged runtime cannot create one under the
dummy video driver on this setup): set ``RUN_ENGINE_SMOKE=1`` (or run
``mise run test-integration``).
"""

from __future__ import annotations

import json
import os

import pytest

from converter.composite.explorer import protocol as slice_protocol
from converter.composite.explorer.models import (
    DECLARED_ACTIONS,
    PROTOCOL_VERSION,
    ROUTE_SEED,
    STORE_OBS_KEYS,
    VisualDiff,
    Witness,
    compute_model_id,
    diff_exec,
    diff_visual,
    known_divergences,
    unexpected_divergences,
)

_engine_opt_in = pytest.mark.skipif(
    not os.environ.get("RUN_ENGINE_SMOKE"),
    reason="engine-backed vertical slice; set RUN_ENGINE_SMOKE=1 to run",
)


# ---------------------------------------------------------------------------
# Fast: hook content (engine APIs from the validated spike must be present)
# ---------------------------------------------------------------------------


def test_route_hook_uses_exact_checkpoint_and_input_apis() -> None:
    from converter.composite.explorer.route_hook import build_route_hook

    text = build_route_hook()
    # Exact checkpoint/restore APIs from plan §3.2 / the spike verdict.
    assert "renpy.game.log.freeze(None)" in text
    assert "_rts_dump((roots, renpy.game.log), buf)" in text
    assert 'log2.unfreeze(roots2, label="_explorer_after_load")' in text
    assert '_rts_loads(cp["data"])' in text
    # Public renpy.rollback must NOT be the checkpoint mechanism.
    assert "renpy.rollback(" not in text.replace("renpy.rollback.rng", "")
    # Non-greedy load restore + auxiliary snapshot/restore.
    assert 'renpy.session["_greedy_rollback"] = False' in text
    assert "rng.setstate" in text
    assert "renpy.game.seen_session" in text
    assert "label _explorer_after_load:" in text
    # Post-draw focus + real SDL event injection + hit testing.
    assert "renpy.display.focus.focus_list" in text
    assert "renpy.display.render.focus_at_point" in text
    assert "renpy.test.testmouse" in text
    # Deterministic seeding before gameplay + real-game route targets.
    assert "rng.seed(seed)" in text
    assert 'renpy.jump_out_of_context("start")' in text
    assert 'renpy.get_screen("interactUI")' in text
    # The witness replay path reads the witness file in replay mode.
    assert "RENPY_ROUTE_WITNESS_IN" in text


def test_store_observation_keys_match_hook() -> None:
    from converter.composite.explorer.route_hook import build_route_hook

    text = build_route_hook()
    for key in STORE_OBS_KEYS:
        assert f'"{key}"' in text, f"hook does not observe store key {key}"


# ---------------------------------------------------------------------------
# Fast: record schema validation + NDJSON reading
# ---------------------------------------------------------------------------


def _write_shard(path, records: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")


def test_read_records_rejects_unknown_and_incomplete(tmp_path) -> None:
    shard = tmp_path / "shard.ndjson"
    _write_shard(
        shard,
        [
            {
                "type": "meta",
                "event": "started",
                "protocol": PROTOCOL_VERSION,
                "mode": "capture",
                "seed": ROUTE_SEED,
                "model_id": "sha256:" + "a" * 40,
            },
            {"type": "mystery", "x": 1},
            {"type": "checkpoint"},  # missing bytes/at
            {"type": "meta", "event": "bogus"},
            "not json at all",
            {"type": "visual_state", "at": "decision", "components": [], "focus": []},
        ],
    )
    records, problems = slice_protocol.read_records(shard)
    # Only the fully valid records survive; nothing is dropped silently.
    assert [r.get("event") for r in records if r.get("type") == "meta"] == ["started"]
    assert len(problems.invalid_records) == 4
    assert len(problems.parse_errors) == 1
    assert problems  # truthy when anything was rejected


def test_read_records_reports_missing_shard(tmp_path) -> None:
    records, problems = slice_protocol.read_records(tmp_path / "nope.ndjson")
    assert records == []
    assert problems.parse_errors and "missing" in problems.parse_errors[0]


def test_meta_done_requires_reason_and_counts(tmp_path) -> None:
    shard = tmp_path / "shard.ndjson"
    _write_shard(
        shard,
        [
            {"type": "meta", "event": "done"},
            {
                "type": "meta",
                "event": "done",
                "reason": "slice-complete",
                "counts": {},
                "timing": {},
            },
        ],
    )
    records, problems = slice_protocol.read_records(shard)
    assert len(records) == 1
    assert len(problems.invalid_records) == 1


# ---------------------------------------------------------------------------
# Fast: witness normalization
# ---------------------------------------------------------------------------


def _situation(node: str = "script.rpy:1") -> dict:
    return {"node": node, "master": ["bg"], "screens": ["quick_menu"]}


def _group(ordinal: int, kind: str = "advance") -> dict:
    events = [{"kind": "mouse_move", "x": 640, "y": 360},
              {"kind": "mouse_down", "button": 1},
              {"kind": "mouse_up", "button": 1}]
    if kind == "input_enter":
        events = [{"kind": "key_down", "key": "K_RETURN"},
                  {"kind": "key_up", "key": "K_RETURN"}]
    return {
        "ordinal": ordinal,
        "kind": kind,
        "guard": _situation(f"script.rpy:{ordinal}"),
        "events": events,
        "note": "",
    }


def _witness_payload() -> dict:
    groups = [
        _group(1, "advance"),
        _group(2, "input_enter"),
        _group(3, "decision_action"),
    ]
    return {
        "protocol_version": PROTOCOL_VERSION,
        "model_id": "sha256:" + "a" * 40,
        "seed": ROUTE_SEED,
        "route": {"decision": "first call screen interactUI"},
        "actions": [{"kind": "screen", "screen": "interactUI", "ordinal": 3}],
        "groups": groups,
        "decision_guard": _situation("script.rpy:99"),
        "child_guard": _situation("intro.rpy:148"),
    }


def test_witness_round_trip_preserves_order_and_events() -> None:
    payload = _witness_payload()
    witness = Witness.from_json(payload)
    assert [g.kind for g in witness.groups] == [
        "advance",
        "input_enter",
        "decision_action",
    ]
    # Component/order fidelity of the canonical event stream.
    assert witness.groups[0].events[0].kind == "mouse_move"
    assert witness.groups[0].events[0].params == {"x": 640, "y": 360}
    assert witness.groups[1].events[0].params["key"] == "K_RETURN"
    again = Witness.from_json(witness.to_json())
    assert again == witness


def test_witness_rejects_missing_or_misplaced_decision_action() -> None:
    payload = _witness_payload()
    payload["groups"] = [_group(1), _group(2, "input_enter")]
    with pytest.raises(ValueError, match="decision_action"):
        Witness.from_json(payload)

    payload = _witness_payload()
    payload["groups"] = [
        _group(1, "decision_action"),
        _group(2, "advance"),
    ]
    with pytest.raises(ValueError, match="last group"):
        Witness.from_json(payload)


def test_witness_rejects_unknown_event_kinds_and_extra_fields() -> None:
    payload = _witness_payload()
    payload["groups"][0]["events"] = [{"kind": "teleport", "x": 1}]
    with pytest.raises(ValueError, match="unknown witness event kind"):
        Witness.from_json(payload)

    payload = _witness_payload()
    payload["groups"][0]["events"] = [{"kind": "mouse_move", "x": 1, "z": 9}]
    with pytest.raises(ValueError, match="unexpected fields"):
        Witness.from_json(payload)


# ---------------------------------------------------------------------------
# Fast: execution/visual key comparison semantics (plan §4.3)
# ---------------------------------------------------------------------------


def test_diff_exec_masks_nothing_but_reports_paths() -> None:
    a = {"node": "intro.rpy:148", "store": {"introStage": "1"}, "next_random": [0.1, 0.2]}
    b = {"node": "intro.rpy:999", "store": {"introStage": "2"}, "next_random": [0.1, 0.2]}
    diffs = diff_exec(a, b)
    assert any("node" in d for d in diffs)
    assert any("store.introStage" in d for d in diffs)
    assert not any("next_random" in d for d in diffs)


def test_known_divergence_classification() -> None:
    known = ["exec.forward_len 3 != 0", "exec.come_from [None, None] != ['x', 'y']"]
    assert known_divergences(known) == known
    assert unexpected_divergences(known) == []
    mixed = known + ["exec.store.introStage '1' != '2'"]
    assert unexpected_divergences(mixed) == mixed[-1:]


def _visual_payload(at: str, *, xpos: float = -10.0, frame: str = "f1") -> dict:
    return {
        "at": at,
        "components": [
            {
                "layer": "master",
                "index": 0,
                "tag": "bgIntro1",
                "zorder": 0,
                "name": "bgIntro1",
                "kind": "ImageReference",
                "source": "bgs/intro/bgIntro1.png",
                "placement": {"xpos": xpos, "ypos": 0.0, "xanchor": 0.0, "yanchor": 0.0},
                "transform": {"alpha": 1.0},
            },
            {
                "layer": "screens",
                "index": 1,
                "tag": "",
                "zorder": 0,
                "name": "",
                "kind": "ScreenDisplayable",
                "source": None,
                "screen": "interactUI",
                "scope_keys": ["areaCode"],
                "placement": {"xpos": None, "ypos": None},
                "transform": {},
            },
        ],
        "focus": [
            {
                "widget": "Button",
                "action": "Jump('intro')",
                "sensitive": True,
                "rect": [10, 20, 30, 40],
                "screen": "interactUI",
            }
        ],
        "screens": [],
        "frame_sha256": frame,
    }


def test_diff_visual_strict_identity_but_animation_placement_soft() -> None:
    from converter.composite.explorer.models import VisualObservation

    cap = VisualObservation.from_json(_visual_payload("decision", xpos=-10.0, frame="f1"))
    rep = VisualObservation.from_json(_visual_payload("decision", xpos=-700.5, frame="f2"))
    result = diff_visual(cap, rep)
    # The moving background's absolute placement and frame hash are declared
    # informational (continuous ATL animation policy).
    assert result.equal
    assert any(".placement.xpos" in d for d in result.soft)
    assert any("frame_sha256" in n for n in result.notes)
    assert result.hard == []


def test_diff_visual_hard_fails_on_identity_focus_or_anchor_changes() -> None:
    from converter.composite.explorer.models import VisualObservation

    cap = VisualObservation.from_json(_visual_payload("decision"))

    different_source = _visual_payload("decision")
    different_source["components"][0]["source"] = "other.png"
    assert not diff_visual(cap, VisualObservation.from_json(different_source)).equal

    reordered = _visual_payload("decision")
    reordered["components"] = list(reversed(reordered["components"]))
    assert not diff_visual(cap, VisualObservation.from_json(reordered)).equal

    moved_button = _visual_payload("decision")
    moved_button["focus"][0]["rect"] = [11, 20, 30, 40]
    assert not diff_visual(cap, VisualObservation.from_json(moved_button)).equal

    moved_anchor = _visual_payload("decision")
    moved_anchor["components"][0]["placement"]["xanchor"] = 0.5
    vdiff: VisualDiff = diff_visual(cap, VisualObservation.from_json(moved_anchor))
    assert not vdiff.equal
    assert any("xanchor" in d for d in vdiff.hard)


# ---------------------------------------------------------------------------
# Fast: coverage verdict (complete only when frontier exhausted + replayed)
# ---------------------------------------------------------------------------


def _capture_verdict_ok() -> slice_protocol.CaptureVerdict:
    return slice_protocol.CaptureVerdict(ok=True, reasons=[])


def _replay_verdict_ok() -> slice_protocol.ReplayVerdict:
    return slice_protocol.ReplayVerdict(ok=True, reasons=[])


def test_coverage_not_complete_when_capture_fails() -> None:
    bad = slice_protocol.CaptureVerdict(ok=False, reasons=["no witness record"])
    cov = slice_protocol.compute_coverage(bad, _replay_verdict_ok(), actions_executed=1)
    assert cov.complete is False
    assert cov.game_coverage == "not-claimed"
    assert cov.scope == "vertical-slice"
    assert cov.slice_frontier["exhausted"] is False


def test_coverage_not_complete_when_replay_fails() -> None:
    bad_replay = slice_protocol.ReplayVerdict(
        ok=False, reasons=["replay ended early: deadline"], decision_hard_diffs=["x != y"]
    )
    cov = slice_protocol.compute_coverage(
        _capture_verdict_ok(), bad_replay, actions_executed=1
    )
    assert cov.complete is False
    assert cov.slice_frontier["replay_verified"] is False


def test_coverage_complete_only_when_frontier_exhausted_and_replayed() -> None:
    cov = slice_protocol.compute_coverage(
        _capture_verdict_ok(), _replay_verdict_ok(), actions_executed=DECLARED_ACTIONS
    )
    assert cov.complete is True
    assert cov.game_coverage == "not-claimed"
    assert cov.slice_frontier["exhausted"] is True
    assert cov.slice_frontier["replay_verified"] is True
    # Even when complete, this must never read as full-game coverage.
    payload = cov.to_json()
    assert payload["game_coverage"] == "not-claimed"
    assert "NOT full-game coverage" in payload["complete_definition"]


def test_coverage_not_complete_with_zero_executed_actions() -> None:
    cov = slice_protocol.compute_coverage(
        _capture_verdict_ok(), _replay_verdict_ok(), actions_executed=0
    )
    assert cov.complete is False


# ---------------------------------------------------------------------------
# Fast: model identity covers policy + hook content
# ---------------------------------------------------------------------------


def test_model_id_depends_on_hook_and_policy() -> None:
    from converter.composite.explorer.route_hook import build_route_hook

    base = compute_model_id(build_route_hook())
    assert base.startswith("sha256:")
    assert base == compute_model_id(build_route_hook())  # stable
    assert base != compute_model_id(build_route_hook() + "\n# changed\n")


# ---------------------------------------------------------------------------
# Fast: capture validation against a synthetic shard
# ---------------------------------------------------------------------------


def _valid_capture_shard_records() -> list[dict]:
    decision_exec = {"node": "script.rpy:6489", "store": {"areaCode": "999"}}
    child_exec = {"node": "intro.rpy:148", "store": {"areaCode": "999"}}
    return [
        {
            "type": "meta",
            "event": "started",
            "protocol": PROTOCOL_VERSION,
            "mode": "capture",
            "seed": ROUTE_SEED,
            "model_id": "sha256:" + "a" * 40,
        },
        {"type": "route_event", "ordinal": 1, "kind": "advance",
         "guard": _situation("intro.rpy:70"), "events": [{"kind": "mouse_up", "button": 1}]},
        {
            "type": "decision",
            "exec": decision_exec,
            "situation": _situation("script.rpy:6489"),
        },
        {"type": "checkpoint", "n": 1, "at": "decision", "bytes": 123456,
         "capture_s": 0.01, "aux_snapshot_s": 0.004, "roots": 42, "log_entries": 61},
        {"type": "visual_state", **_visual_payload("decision")},
        {
            "type": "action",
            "ordinal": 3,
            "screen": "interactUI",
            "action": "Jump('intro')",
            "rect": [10, 20, 30, 40],
            "candidates": ["Jump('intro')"],
            "hittest": {"verified": True, "hit": "Jump('intro')", "cx": 25, "cy": 40},
            "driver": "sdl",
            "events": [{"kind": "mouse_up", "button": 1}],
        },
        {"type": "child", "exec": child_exec, "situation": _situation("intro.rpy:148")},
        {"type": "visual_state", **_visual_payload("child", frame="fc")},
        {"type": "witness", **_witness_payload()},
        {
            "type": "restore_verify",
            "target": "decision",
            "exec_diffs": [],
            "visual_diffs": [],
            "exec_equal": True,
            "visual_equal": True,
        },
        {
            "type": "coverage",
            "scope": "vertical-slice",
            "complete": False,
            "replay_verified": False,
            "game_coverage": "not-claimed",
            "slice_frontier": {"declared_actions": 1, "exhausted": True},
        },
        {"type": "meta", "event": "done", "reason": "slice-complete",
         "mode": "capture", "counts": {}, "timing": {}, "rss": {}},
    ]


def test_validate_capture_accepts_a_complete_slice_shard(tmp_path) -> None:
    shard = tmp_path / "capture.ndjson"
    _write_shard(shard, _valid_capture_shard_records())
    records, problems = slice_protocol.read_records(shard)
    assert not problems, problems.to_json()
    verdict = slice_protocol.validate_capture(records, problems)
    assert verdict.ok, verdict.reasons


@pytest.mark.parametrize(
    "mutation, expected",
    [
        ({"op": "drop", "rtype": "checkpoint"}, "checkpoint"),
        ({"op": "drop", "rtype": "witness"}, "witness"),
        ({"op": "drop", "rtype": "restore_verify"}, "restore"),
        ({"op": "drop", "rtype": "action"}, "executed screen action"),
        ({"op": "hittest_fail"}, "focus_at_point"),
        ({"op": "done_reason", "value": "deadline"}, "ended early"),
        ({"op": "extra_error"}, "engine errors"),
        ({"op": "witness_no_input"}, "input_enter"),
    ],
)
def test_validate_capture_catches_contract_violations(tmp_path, mutation, expected) -> None:
    records = _valid_capture_shard_records()
    op = mutation["op"]
    if op == "drop":
        records = [r for r in records if r.get("type") != mutation["rtype"]]
    elif op == "hittest_fail":
        for r in records:
            if r.get("type") == "action":
                r["hittest"]["verified"] = False
    elif op == "done_reason":
        for r in records:
            if r.get("type") == "meta" and r.get("event") == "done":
                r["reason"] = mutation["value"]
    elif op == "extra_error":
        records.append({"type": "error", "where": "interact", "error": "boom"})
    elif op == "witness_no_input":
        for r in records:
            if r.get("type") == "witness":
                r["groups"] = [g for g in r["groups"] if g["kind"] != "input_enter"]

    shard = tmp_path / "capture.ndjson"
    _write_shard(shard, records)
    parsed, problems = slice_protocol.read_records(shard)
    verdict = slice_protocol.validate_capture(parsed, problems)
    assert not verdict.ok
    assert any(expected in reason for reason in verdict.reasons), verdict.reasons


def test_validate_capture_rejects_premature_complete_claim(tmp_path) -> None:
    records = _valid_capture_shard_records()
    for r in records:
        if r.get("type") == "coverage":
            r["complete"] = True
            r["replay_verified"] = False
    shard = tmp_path / "capture.ndjson"
    _write_shard(shard, records)
    parsed, problems = slice_protocol.read_records(shard)
    verdict = slice_protocol.validate_capture(parsed, problems)
    assert not verdict.ok
    assert any("before witness replay" in reason for reason in verdict.reasons)


# ---------------------------------------------------------------------------
# Fast: replay validation + key comparison against capture references
# ---------------------------------------------------------------------------


def test_validate_replay_detects_incomplete_dispatch(tmp_path) -> None:
    records = _valid_capture_shard_records()
    shard = tmp_path / "capture.ndjson"
    _write_shard(shard, records)
    parsed, problems = slice_protocol.read_records(shard)
    assert not problems
    witness = slice_protocol.normalize_witness(
        slice_protocol.first_of_type(parsed, "witness")
    )

    # The replay stalled after the first group: a guard never matched again.
    replay_records = [
        {
            "type": "meta",
            "event": "started",
            "protocol": PROTOCOL_VERSION,
            "mode": "replay",
            "seed": ROUTE_SEED,
            "model_id": witness.model_id,
        },
        {"type": "route_event", "ordinal": 1, "kind": "advance",
         "guard": _situation("intro.rpy:70"),
         "events": [{"kind": "mouse_up", "button": 1}],
         "group": _group(1)},
        {"type": "meta", "event": "done",
         "reason": "replay-guard-unsatisfied:want=script.rpy:2 got=script.rpy:2x",
         "mode": "replay", "counts": {}, "timing": {}, "rss": {}},
    ]
    verdict = slice_protocol.validate_replay(
        replay_records,
        slice_protocol.ShardProblems(),
        witness,
        slice_protocol.capture_visuals(parsed),
        slice_protocol.capture_execs(parsed),
        witness.groups,
    )
    assert not verdict.ok
    assert any("dispatched 1 event groups" in r for r in verdict.reasons)
    assert any("ended early" in r for r in verdict.reasons)


def test_validate_replay_detects_mutated_group_events(tmp_path) -> None:
    records = _valid_capture_shard_records()
    shard = tmp_path / "capture.ndjson"
    _write_shard(shard, records)
    parsed, _problems = slice_protocol.read_records(shard)
    witness = slice_protocol.normalize_witness(
        slice_protocol.first_of_type(parsed, "witness")
    )
    mutated = _group(1)
    mutated["events"] = [{"kind": "mouse_move", "x": 1, "y": 2},
                         {"kind": "mouse_down", "button": 1},
                         {"kind": "mouse_up", "button": 1}]
    replay_records = [
        {
            "type": "meta",
            "event": "started",
            "protocol": PROTOCOL_VERSION,
            "mode": "replay",
            "seed": ROUTE_SEED,
            "model_id": witness.model_id,
        },
    ] + [
        {
            "type": "route_event",
            "ordinal": g.ordinal,
            "kind": g.kind,
            "guard": mutated["guard"] if g.ordinal == 1 else g.guard.to_json(),
            "events": [e.to_json() for e in g.events],
            "group": mutated if g.ordinal == 1 else g.to_json(),
        }
        for g in witness.groups
    ] + [
        {"type": "meta", "event": "done", "reason": "replay-complete",
         "mode": "replay", "counts": {}, "timing": {}, "rss": {}},
    ]
    verdict = slice_protocol.validate_replay(
        replay_records,
        slice_protocol.ShardProblems(),
        witness,
        slice_protocol.capture_visuals(parsed),
        slice_protocol.capture_execs(parsed),
        witness.groups,
    )
    assert not verdict.ok
    assert any("different SDL events" in r for r in verdict.reasons)


def test_validate_replay_passes_on_identical_keys(tmp_path) -> None:
    records = _valid_capture_shard_records()
    shard = tmp_path / "capture.ndjson"
    _write_shard(shard, records)
    parsed, _problems = slice_protocol.read_records(shard)
    witness = slice_protocol.normalize_witness(
        slice_protocol.first_of_type(parsed, "witness")
    )
    decision_exec = slice_protocol.first_of_type(parsed, "decision")["exec"]
    child_exec = slice_protocol.first_of_type(parsed, "child")["exec"]

    replay_records = [
        {
            "type": "meta",
            "event": "started",
            "protocol": PROTOCOL_VERSION,
            "mode": "replay",
            "seed": ROUTE_SEED,
            "model_id": witness.model_id,
        },
    ]
    for cap_g in witness.groups:
        replay_records.append(
            {
                "type": "route_event",
                "ordinal": cap_g.ordinal,
                "kind": cap_g.kind,
                "guard": cap_g.guard.to_json(),
                "events": [e.to_json() for e in cap_g.events],
                "group": cap_g.to_json(),
            }
        )
    replay_records.append(
        {
            "type": "replay_obs",
            "at": "decision",
            "exec": decision_exec,
            "visual": _visual_payload("decision"),
        }
    )
    replay_records.append(
        {
            "type": "replay_obs",
            "at": "child",
            "exec": child_exec,
            "visual": _visual_payload("child", frame="fc"),
        }
    )
    replay_records.append(
        {
            "type": "meta",
            "event": "done",
            "reason": "replay-complete",
            "mode": "replay",
            "counts": {},
            "timing": {},
            "rss": {},
        }
    )
    verdict = slice_protocol.validate_replay(
        replay_records,
        slice_protocol.ShardProblems(),
        witness,
        slice_protocol.capture_visuals(parsed),
        slice_protocol.capture_execs(parsed),
        witness.groups,
    )
    assert verdict.ok, verdict.reasons


def test_validate_replay_fails_on_child_visual_divergence(tmp_path) -> None:
    records = _valid_capture_shard_records()
    shard = tmp_path / "capture.ndjson"
    _write_shard(shard, records)
    parsed, _problems = slice_protocol.read_records(shard)
    witness = slice_protocol.normalize_witness(
        slice_protocol.first_of_type(parsed, "witness")
    )
    replay_records = [
        {
            "type": "meta",
            "event": "started",
            "protocol": PROTOCOL_VERSION,
            "mode": "replay",
            "seed": ROUTE_SEED,
            "model_id": witness.model_id,
        },
        {"type": "replay_obs", "at": "decision",
         "exec": {"node": "script.rpy:6489"},
         "visual": _visual_payload("decision")},
        # Different source -> hard visual divergence at the child.
        {"type": "replay_obs", "at": "child",
         "exec": {"node": "intro.rpy:148"},
         "visual": _visual_payload("child", frame="OTHER")},
    ]
    other = _visual_payload("child", frame="fc")
    other["components"][0]["source"] = "diverged.png"
    replay_records[-1]["visual"] = other
    replay_records.append(
        {"type": "meta", "event": "done", "reason": "replay-complete",
         "mode": "replay", "counts": {}, "timing": {}, "rss": {}}
    )
    verdict = slice_protocol.validate_replay(
        replay_records,
        slice_protocol.ShardProblems(),
        witness,
        slice_protocol.capture_visuals(parsed),
        slice_protocol.capture_execs(parsed),
        witness.groups,
    )
    assert not verdict.ok
    assert verdict.child_hard_diffs, "expected a child hard diff"


def test_replay_requires_matching_model_and_seed(tmp_path) -> None:
    records = _valid_capture_shard_records()
    shard = tmp_path / "capture.ndjson"
    _write_shard(shard, records)
    parsed, _problems = slice_protocol.read_records(shard)
    witness = slice_protocol.normalize_witness(
        slice_protocol.first_of_type(parsed, "witness")
    )
    replay_records = [
        {
            "type": "meta",
            "event": "started",
            "protocol": PROTOCOL_VERSION,
            "mode": "replay",
            "seed": ROUTE_SEED + 1,
            "model_id": "sha256:" + "b" * 40,
        },
        {"type": "meta", "event": "done", "reason": "replay-complete",
         "mode": "replay", "counts": {}, "timing": {}, "rss": {}},
    ]
    verdict = slice_protocol.validate_replay(
        replay_records,
        slice_protocol.ShardProblems(),
        witness,
        slice_protocol.capture_visuals(parsed),
        slice_protocol.capture_execs(parsed),
        witness.groups,
    )
    assert not verdict.ok
    assert any("model_id" in r for r in verdict.reasons)
    assert any("seed" in r for r in verdict.reasons)


# ---------------------------------------------------------------------------
# Engine-backed vertical slice (opt-in, real staged game)
# ---------------------------------------------------------------------------


@_engine_opt_in
def test_vertical_slice_capture_replay_on_real_game(tmp_path) -> None:
    """The full Phase-2 slice: route -> decision -> one verified action ->
    exact checkpoint restore -> witness replay from a clean start."""
    from converter.composite.config import load_composite_config
    from converter.composite.explorer.route_runner import run_vertical_slice

    cfg = load_composite_config()
    result = run_vertical_slice(
        cfg,
        tmp_path / "slice",
        deadline_s=420.0,
    )

    detail = (
        f"verdict={result.verdict} "
        f"capture_done={result.capture.done_reason if result.capture else None} "
        f"replay_done={result.replay.done_reason if result.replay else None} "
        f"reasons={result.reasons[:8]}"
    )
    assert result.capture is not None and result.capture.started, (
        f"capture never started: {detail} tail={result.capture.log_tail[-1500:] if result.capture else ''}"
    )
    assert result.capture_ok, detail
    assert result.capture.done_reason == "slice-complete", (
        f"{detail} tail={result.capture.log_tail[-1500:]}"
    )
    assert result.replay_ok, detail
    assert result.replay.done_reason == "replay-complete", (
        f"{detail} tail={result.replay.log_tail[-1500:] if result.replay else ''}"
    )

    scene_events = [r for r in result.capture.records if r.get("type") == "scene_event"]
    say_events = [r for r in result.capture.records if r.get("type") == "say_event"]
    assert scene_events, "actual master-layer scene events are missing"
    assert say_events, "executed Say events are missing"
    orders = [
        r["order"]
        for r in result.capture.records
        if r.get("type") in ("scene_event", "say_event")
    ]
    assert orders == sorted(set(orders)), "association execution order is not strictly increasing"
    assert any(r.get("speaker") for r in say_events)
    assert any(r.get("speaker") is None for r in say_events)

    # Route evidence: witness file with semantic actions AND canonical events.
    assert result.witness_path is not None and result.witness_path.exists()
    witness = json.loads(result.witness_path.read_text(encoding="utf-8"))
    kinds = [g["kind"] for g in witness["groups"]]
    assert kinds.count("decision_action") == 1
    assert kinds[-1] == "decision_action"
    assert "input_enter" in kinds, "route must include the canonical input step"
    assert kinds.count("advance") >= 1
    # Every group carries real SDL/key events (canonical input, plan §4.4).
    for group in witness["groups"]:
        assert group["events"], f"group {group['ordinal']} has no events"
        for event in group["events"]:
            assert event["kind"] in {
                "mouse_move",
                "mouse_down",
                "mouse_up",
                "key_down",
                "key_up",
            }
    # The decision action was hit-test verified and SDL driven.
    actions = [
        r
        for r in result.capture.records
        if r.get("type") == "action"
    ]
    assert len(actions) == 1
    assert actions[0]["driver"] == "renpy.run+sdl"
    assert actions[0]["hittest"]["verified"] is True
    assert actions[0]["screen"] == "interactUI"

    # Exact checkpoint at the decision, restored without divergence.
    checkpoints = [
        r for r in result.capture.records if r.get("type") == "checkpoint"
    ]
    assert len(checkpoints) == 1 and checkpoints[0]["bytes"] > 0
    restores = [
        r for r in result.capture.records if r.get("type") == "restore_verify"
    ]
    assert len(restores) == 1
    assert restores[0]["exec_equal"] is True
    assert restores[0]["visual_equal"] is True

    # Replay produced decision + child observations matching the capture.
    replay_obs = [
        r for r in result.replay.records if r.get("type") == "replay_obs"
    ]
    assert sorted(r["at"] for r in replay_obs) == ["child", "decision"]

    # Coverage verdict: slice frontier exhausted; never a game-coverage claim.
    assert result.complete is True
    assert result.coverage["slice_frontier"]["exhausted"] is True
    assert result.coverage["slice_frontier"]["replay_verified"] is True
    assert result.coverage["game_coverage"] == "not-claimed"

    # Measurements must exist for the Phase-2 record.
    m = result.summary["measurements"]
    assert m["capture"]["checkpoint_bytes"] > 0
    assert m["capture"]["timing"]["capture_s"]["n"] >= 1
    assert m["replay"]["elapsed_host_s"] > 0
