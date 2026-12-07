"""Executable playthrough smoke test (engine-backed, opt-in).

The playthrough captured ZERO states across three full runs while spending
~110 s each: the hook's state dict was missing ``tag_counts`` and the first
new showing tag raised KeyError, which the source-substring tests could not
see. This test runs the REAL playthrough against the staged game and fails
unless at least one state was captured.

Opt-in because it launches the engine (~1 min): set
``RUN_ENGINE_SMOKE=1`` (or run ``mise run test-integration``).
"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("RUN_ENGINE_SMOKE"),
    reason="engine-backed smoke test; set RUN_ENGINE_SMOKE=1 to run",
)


def test_playthrough_captures_at_least_one_state(
    tmp_path,
) -> None:
    from converter.composite.config import load_composite_config
    from converter.composite.playthrough import run_playthrough

    cfg = load_composite_config()
    result = run_playthrough(
        cfg,
        tmp_path / "pt-shard",
        max_interactions=40,
        timeout=240.0,
    )
    assert result.shard_path is not None, f"no shard: {result.done_reason}"
    assert result.states >= 1, (
        "the playthrough captured no states — capture is broken "
        f"(done={result.done_reason}, errors={result.errors}, "
        f"interactions={result.interactions})"
    )
