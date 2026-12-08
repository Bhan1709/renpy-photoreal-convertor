"""Phase-1 explorer checkpoint spike (engine-backed, opt-in).

Disposable feasibility probe for ``plan.md`` §7 Phase 1: proves or rejects
exact in-memory Ren'Py checkpoints via ``freeze`` + ``dump((roots, log))``
capture and ``loads`` + ``unfreeze(..., label=...)`` restore through an
explorer after-load label. Public ``renpy.rollback`` is NOT used.

Opt-in because it launches the real engine (a window opens for the duration;
the staged runtime cannot create one under the dummy video driver on this
setup): set ``RUN_ENGINE_SMOKE=1`` (or run ``mise run test-integration``).
"""

from __future__ import annotations

import os

import pytest

_engine_opt_in = pytest.mark.skipif(
    not os.environ.get("RUN_ENGINE_SMOKE"),
    reason="engine-backed spike; set RUN_ENGINE_SMOKE=1 to run",
)


def test_spike_hook_builds_and_uses_engine_apis() -> None:
    """Fast (non-engine) sanity check of the generated hook text."""
    from converter.composite.explorer.spike_hook import build_spike_hook

    text = build_spike_hook()
    # The exact checkpoint/restore APIs from plan §3.2 must be present.
    assert "renpy.game.log.freeze(None)" in text
    assert "_ce_dump((roots, renpy.game.log), buf)" in text
    assert "log2.unfreeze(roots2, label=\"_explorer_after_load\")" in text
    assert "_ce_loads(cp[\"data\"])" in text
    # Public renpy.rollback must NOT be the checkpoint mechanism.
    assert "renpy.rollback(" not in text.replace("renpy.rollback.rng", "")
    # Non-greedy load restore + auxiliary snapshot/restore.
    assert 'renpy.session["_greedy_rollback"] = False' in text
    assert "rng.setstate" in text
    assert "renpy.game.seen_session" in text
    # Explorer after-load label, not _after_load.
    assert "label _explorer_after_load:" in text
    # Post-draw focus + real SDL event injection + hit testing.
    assert "renpy.display.focus.focus_list" in text
    assert "renpy.display.render.focus_at_point" in text
    assert "renpy.test.testmouse" in text
    # Fixture elements required by the plan phase.
    assert "label spike_branch_a" in text
    assert "label spike_branch_b" in text
    assert "action If(" in text
    assert "sensitive persistent.spike_flag" in text
    assert "renpy.random.randint" in text


@_engine_opt_in
def test_explorer_checkpoint_spike_roundtrip(tmp_path) -> None:
    """A→B→A restore cycles must be exact across the whole fixture."""
    from converter.composite.config import load_composite_config
    from converter.composite.explorer.spike_runner import run_spike

    cfg = load_composite_config()
    result = run_spike(
        cfg,
        tmp_path / "spike",
        cycles=100,
        run_compare_cycles=3,
        deadline_s=600.0,
    )

    detail = (
        f"verdict={result.verdict} done={result.done_reason} "
        f"cycles={result.cycles} errors={result.errors} "
        f"mismatches={result.mismatches[:4]} "
        f"elapsed={result.elapsed_host_s}s"
    )
    assert result.started, f"engine never started the fixture: {detail}"
    assert result.done_reason == "cycles-complete", detail
    assert result.verdict == "GO", f"{detail} reasons={result.reasons}"
    assert result.errors == 0, f"{detail} tail={result.worker_log_tail[-1500:]}"
    assert result.mismatches == [], detail
    # Real-input evidence: at least one SDL-driven action whose target was
    # verified as the topmost focus at its center before clicking.
    assert result.hit_tests >= 1 and result.hit_verified == result.hit_tests
    # Measurements must exist for the spike record.
    assert result.checkpoint_bytes and result.checkpoint_bytes > 0
    assert result.timing.get("restore_unfreeze_s", {}).get("n", 0) > 0
