"""Tests for runtime_export host-side helpers (no Ren'Py runtime needed)."""

from __future__ import annotations

import json
from pathlib import Path

from converter.composite.runtime_export import (
    COMMAND_NAME,
    HOOK_FILENAME,
    HOOK_RPY,
    isolate_archives,
    read_shard_summary,
    remove_hook,
    restore_archives,
    write_hook,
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
