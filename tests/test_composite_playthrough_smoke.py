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

import json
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


def test_target_label_captures_effective_store(tmp_path) -> None:
    from converter.composite.config import load_composite_config
    from converter.composite.playthrough import run_playthrough

    cfg = load_composite_config()
    result = run_playthrough(
        cfg,
        tmp_path / "pt-dnd",
        max_interactions=200,
        timeout=90.0,
        target_label="dndAdventure1",
        capture_store=True,
    )
    assert result.shard_path is not None, f"no shard: {result.done_reason}"
    records = [
        json.loads(line)
        for line in result.shard_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    states = [record for record in records if record.get("type") == "state"]
    assert states, "targeted playthrough captured no visual states"
    assert any(
        (state.get("symbolic_overrides") or {}).get("dndCurrentAdventure")
        == "dndAdventure1"
        for state in states
    ), "effective dndCurrentAdventure was not captured at a visual site"


def test_playthrough_targets_runs_each_label_with_full_store(tmp_path, monkeypatch) -> None:
    from converter.composite.config import load_composite_config
    from converter.composite.playthrough import run_playthrough_targets

    cfg = load_composite_config()
    calls = []

    def fake_run(_config, out_dir, **kwargs):
        calls.append((out_dir, kwargs))
        return object()

    monkeypatch.setattr(
        "converter.composite.playthrough.run_playthrough",
        fake_run,
    )
    results = run_playthrough_targets(
        cfg,
        tmp_path,
        ("first", "second"),
        target_stores={"second": {"reformPoints": 150}},
    )
    assert len(results) == 2
    assert [call[1]["target_label"] for call in calls] == ["first", "second"]
    assert all(call[1]["capture_store"] for call in calls)
    assert calls[0][0] != calls[1][0]
    assert calls[0][1]["store_overrides"] == {}
    assert calls[1][1]["store_overrides"] == {"reformPoints": 150}


def test_hook_applies_declared_store_overrides_only_for_target() -> None:
    from converter.composite.playthrough import PLAYTHROUGH_HOOK_RPY

    body = PLAYTHROUGH_HOOK_RPY.replace("@@GUI_SCREEN_NAMES@@", "()")
    assert "RENPY_EXPORT_STORE_OVERRIDES" in body
    assert 'renpy.store.__dict__[str(_name)] = _value' in body
    assert '"store_overrides": _STORE_OVERRIDES' in body
    assert "_ce_label_execute" in body
    assert 'renpy.ast.Label.execute = _ce_label_execute' in body
    assert "_st[\"target_store_applied\"]" in body


def test_hook_captures_transient_screens_and_imagebuttons() -> None:
    from converter.composite.playthrough import PLAYTHROUGH_HOOK_RPY

    body = PLAYTHROUGH_HOOK_RPY.replace("@@GUI_SCREEN_NAMES@@", "()")
    assert "_ce_snapshot_screens" in body
    assert "_orig_screen_update = renpy.display.screen.ScreenDisplayable.update" in body
    assert "def _ce_screen_update(self, *args, **kwargs):" in body
    assert 'if cls == "ImageButton":' in body
    assert "image_child = d.get_child()" in body


def test_cli_parses_target_assignments() -> None:
    from converter.composite.__main__ import _parse_target_assignments

    parsed = _parse_target_assignments(
        ["q21Skip1:reformPoints=150", "q21Skip1:buyEquipment=true"]
    )
    assert parsed == {
        "q21Skip1": {"reformPoints": 150, "buyEquipment": True}
    }
    for bad in ("noLabel", "q21Skip1:", "q21Skip1:name=", "q21Skip1:name=not-json"):
        try:
            _parse_target_assignments([bad])
        except ValueError:
            pass
        else:  # pragma: no cover - failure detail
            pytest.fail(f"invalid assignment accepted: {bad}")
