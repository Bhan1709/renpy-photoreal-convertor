"""Tests for runtime_export host-side helpers (no Ren'Py runtime needed)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from converter.composite.config import DEFAULT_CONFIG_PATH, load_composite_config
from converter.composite.runtime_export import (
    COMMAND_NAME,
    HOOK_FILENAME,
    HOOK_RPY,
    ISOLATION_MARKER,
    isolate_archives,
    read_shard_summary,
    recover_isolated_archives,
    remove_hook,
    require_python3_runtime,
    restore_archives,
    write_hook,
    write_isolation_marker,
)


def test_hook_template_registers_headless_command() -> None:
    assert "init 999 python hide:" in HOOK_RPY
    assert f'register_command("{COMMAND_NAME}", export_introspect)' in HOOK_RPY
    assert "--out" in HOOK_RPY
    assert "RENPY_EXPORT_SAVEDIR" in HOOK_RPY


def test_walk_label_boundary_returns_instead_of_descending() -> None:
    """A label reached via node.next is the END of the previous label."""
    body = HOOK_RPY.split('elif cls == "Label":', 1)[1].split(
        'elif cls == "Return":', 1
    )[0]
    assert "rstack[:-1]" in body
    assert "_ce_resume_site(rstack[-1])" in body
    assert "succ.append((node.next" not in body


def test_defaults_are_not_script_produced_branch_values() -> None:
    body = HOOK_RPY.split("_ce_assigned_values: dict = {}", 1)[1].split(
        "def _ce_branch_assumptions", 1
    )[0]
    assert "_ce_store_defaults.items()" not in body


def test_nested_image_capture_inspects_unselected_layers() -> None:
    assert "for _raw in _ce_layer_raw_images(_layer):" in HOOK_RPY
    assert 'getattr(layer, "conditions", None)' in HOOK_RPY


def test_ungrounded_default_check_is_narrow() -> None:
    """Do not reject a state when another grounded dim explains the branch."""
    assert "if _cv in _active_cond_vars:" in HOOK_RPY
    assert "if any(v in combo for v in _other_vars):" in HOOK_RPY
    assert "if obs != repr(_CE_UNKNOWN)" in HOOK_RPY


def test_hook_bodies_compile_as_python3() -> None:
    """The hooks are 5k-line STRINGS: a syntax error surfaces only when the
    20-minute introspection run fails at game start. Compiling them here
    catches unbalanced blocks before that. Ren'Py compiles the whole .rpy at
    startup, so the Python-3 requirement is real for every Ren'Py 7.x (all
    Python 2.7, 7.6 included) — see require_python3_runtime."""
    from converter.composite.playthrough import PLAYTHROUGH_HOOK_RPY

    def _python_body(hook: str, placeholder: str = "@@") -> str:
        # Ren'Py compiles the `init 999 python hide:` block: drop the header
        # lines, dedent one level, and substitute the host-side placeholders.
        lines = hook.replace(placeholder, "('sub','stituted')").split("\n")
        start = next(i for i, line in enumerate(lines) if line and line[0] in " \t")
        return "\n".join(
            line.removeprefix("    ") for line in lines[start:]
        )

    compile(_python_body(HOOK_RPY), "export_hook", "exec")
    compile(
        _python_body(PLAYTHROUGH_HOOK_RPY, "@@GUI_SCREEN_NAMES@@"),
        "playthrough_hook",
        "exec",
    )


def test_python3_floor_refuses_a_renpy7_runtime() -> None:
    """Every Ren'Py 7.x runs Python 2.7 (7.6 included), so it cannot compile
    the hook. The check must say so before the run, not from a game-side
    SyntaxError."""
    cfg = load_composite_config(DEFAULT_CONFIG_PATH)
    floor = require_python3_runtime(cfg)  # this repo stages a Ren'Py 8.3.2 game
    assert "8" in floor or "interpreter" in floor

    py7 = replace(
        cfg,
        runtime_version="7.6.3",
        runtime_executable=cfg.runtime_executable,
    )
    with pytest.raises(ValueError, match="Python 2"):
        require_python3_runtime(py7)

    # No version string: the interpreter layout is the second signal. A
    # Ren'Py 8 SDK bundles Python at lib/py3-<platform>/python.exe.
    py7_path = replace(
        cfg,
        runtime_version="",
        runtime_executable=Path("game/lib/windows-x86_64/python.exe"),
    )
    with pytest.raises(ValueError, match="py3"):
        require_python3_runtime(py7_path)


def test_carried_seed_uses_action_label_not_target() -> None:
    """Jump/Call ACTIONS store the label in `.label`; AST nodes use `.target`."""
    assert 'target = getattr(act, "label", None) or getattr(act, "target", None)' in HOOK_RPY


def test_carried_seed_dedupes_per_click_assignment_set() -> None:
    """One (screen, target) pair has ~110 replay buttons with distinct accs."""
    body = HOOK_RPY.split("def _ce_seed_carried():", 1)[1].split(
        "def _ce_seed_carried_fallback():", 1
    )[0]
    assert "_pair = (" in body
    assert "sorted((k, repr(v)) for k, v in (_acc or {}).items())" in body


def test_carried_sites_deduped_by_full_store() -> None:
    """The album's show sites carry each replay's leftovers; deduping them
    by what the screen DRAWS kept 2 of 446 stores and the photo viewer
    resolved its states from store defaults."""
    assert "screen_carry_sites" in HOOK_RPY
    assert '_cke = ("carry:" + _sp[0], repr(sorted(_snap.items())))' in HOOK_RPY
    assert (
        '("carry:" + snm, repr(sorted(snap.items()))) not in _ce_carry_seen'
        in HOOK_RPY
    )


def test_carried_projection_matches_click_branch_values() -> None:
    """Sites from other photo-album branches share the label but not the
    branch; unioning their screens' variables made the projection cover the
    whole album (579 variables) and the cap spent on arbitrary stores."""
    body = HOOK_RPY.split("def _ce_seed_carried():", 1)[1].split(
        "def _ce_seed_carried_fallback():", 1
    )[0]
    assert "k not in _osnap or _acc[k] not in _osnap[k]" in body


def test_carried_seeding_is_coverage_first() -> None:
    """Every click-only label gets its base seed before any pair spends the
    budget on store variants."""
    body = HOOK_RPY.split("def _ce_seed_carried():", 1)[1].split(
        "def _ce_seed_carried_fallback():", 1
    )[0]
    assert "_informative_only" in body
    assert body.count("_ce_seed_pair(") >= 3


def test_carried_tag_includes_projection() -> None:
    """A pair's seeds share one claim namespace otherwise, and the 4-slot
    per-node cap evicted every store after the first four."""
    body = HOOK_RPY.split("def _ce_seed_carried():", 1)[1].split(
        "def _ce_seed_carried_fallback():", 1
    )[0]
    assert "(_snm, _tgt, _acck, _pkey)" in body


def test_screen_ungrounded_dim_with_grounded_siblings_is_unresolved() -> None:
    """A dim the path never assigned keeps the store default; when every
    sibling site grounds it to a layer-rendering value that default
    fabricates a partial stack (the photo viewer's body without a face)."""
    body = HOOK_RPY.split("def _ce_resolve_screen_states(rel_vars):", 1)[
        1
    ].split("states, used_images, err = _ce_resolve_screen_states", 1)[0]
    assert "len(_siblings) >= 2" in body
    assert "_unknown_dims.append(_v2)" in body
    assert "repr(_sv) == repr(_d2)" in body


def test_carried_namespace_propagates_through_path() -> None:
    body = HOOK_RPY.split("def _ce_drain():", 1)[1]
    assert "_carried0," in body
    assert "_ce_try_claim(node, st0, r0, _carried0)" in body


def test_carried_seed_applies_click_assignments_unconditionally() -> None:
    body = HOOK_RPY.split("def _ce_seed_carried():", 1)[1].split(
        "def _ce_seed_carried_fallback():", 1
    )[0]
    assert "_vm[_av] = frozenset([_avv])" in body
    assert "if _av in _ce_tracked_vars" not in body


def test_write_and_remove_hook(tmp_path: Path) -> None:
    game = tmp_path / "game"
    game.mkdir()
    hook = write_hook(game)
    assert hook == game / HOOK_FILENAME
    assert hook.read_text(encoding="utf-8").startswith("# Temporary composite-export hook.")
    rpyc = hook.with_suffix(".rpyc")
    rpyc.write_bytes(b"x")
    remove_hook(hook)
    assert not hook.exists()
    assert not rpyc.exists()


def test_remove_hook_ignores_missing(tmp_path: Path) -> None:
    remove_hook(tmp_path / "does_not_exist.rpy")


def test_isolate_and_restore_archives(tmp_path: Path) -> None:
    game = tmp_path / "game"
    game.mkdir()
    (game / "archive.rpa").write_bytes(b"")
    extracted = game / "archive"
    extracted.mkdir()
    (extracted / "social.rpyc").write_bytes(b"")
    holding = tmp_path / "holding"
    holding.mkdir()

    moved = isolate_archives(game, holding)
    assert len(moved) == 1
    assert not extracted.exists()
    assert (holding / "archive").is_dir()

    restored = restore_archives(moved)
    assert restored == [str(extracted)]
    assert (extracted / "social.rpyc").exists()


def test_isolate_archives_skips_missing_dir(tmp_path: Path) -> None:
    game = tmp_path / "game"
    game.mkdir()
    (game / "only.rpa").write_bytes(b"")
    holding = tmp_path / "holding"
    holding.mkdir()
    assert isolate_archives(game, holding) == []


def test_isolation_marker_recovers_after_a_hard_kill(tmp_path: Path) -> None:
    """A SIGKILL skips every finally: the extracted archive copies stay
    parked outside game/ with nothing telling the next run where they went.
    The marker lives in the report dir so it survives, and the next run
    restores from it."""
    game = tmp_path / "game"
    game.mkdir()
    (game / "archive.rpa").write_bytes(b"")
    extracted = game / "archive"
    extracted.mkdir()
    (extracted / "social.rpyc").write_bytes(b"")
    holding = tmp_path / "report" / "holding"
    holding.mkdir(parents=True)
    marker = tmp_path / "report" / ISOLATION_MARKER

    moved = isolate_archives(game, holding)
    write_isolation_marker(marker, moved)
    assert marker.exists()
    assert not extracted.exists()

    # The next run recovers BEFORE isolating: the copies are back where the
    # game expects them, and a normal isolation cycle works again.
    assert recover_isolated_archives(marker) == [str(extracted)]
    assert (extracted / "social.rpyc").exists()
    assert not marker.exists()
    moved2 = isolate_archives(game, tmp_path / "holding2")
    assert [(src, dst.relative_to(tmp_path / "holding2")) for src, dst in moved2] == [
        (extracted, Path("archive"))
    ]
    restore_archives(moved2)
    assert (extracted / "social.rpyc").exists()


def test_isolation_marker_survives_a_truncated_write(tmp_path: Path) -> None:
    """A marker written mid-crash must not wedge every later run."""
    marker = tmp_path / ISOLATION_MARKER
    marker.write_text('{"isolated": [{"from": ', encoding="utf-8")
    assert recover_isolated_archives(marker) == []
    assert marker.exists(), "a truncated marker is left for inspection"


def test_isolation_marker_absent_is_a_no_op(tmp_path: Path) -> None:
    assert recover_isolated_archives(tmp_path / ISOLATION_MARKER) == []


def test_read_shard_summary(tmp_path: Path) -> None:
    shard = tmp_path / "introspect.ndjson"
    records = [
        {"type": "meta", "renpy_version": "8.3.2", "screen_width": 1920, "screen_height": 1080},
        {"type": "image_def", "name": "ha", "tag": "ha", "attributes": [], "components": []},
        {"type": "usage", "statement": "show", "name": "ha", "tag": "ha"},
        {"type": "character", "variable": "h", "name": "Hazel"},
        {"type": "error", "where": "image:x", "error": "boom"},
        "not-json",
        "{broken",
    ]
    shard.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    counts, meta, errors = read_shard_summary(shard)
    assert counts == {"meta": 1, "image_def": 1, "usage": 1, "character": 1, "error": 1}
    assert meta is not None and meta["renpy_version"] == "8.3.2"
    assert errors == ["image:x: boom"]


def test_read_shard_summary_missing_file(tmp_path: Path) -> None:
    counts, meta, errors = read_shard_summary(tmp_path / "nope.ndjson")
    assert sum(counts.values()) == 0
    assert meta is None
    assert errors == []
