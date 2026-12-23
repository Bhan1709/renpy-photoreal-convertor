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
    HOOK_VERSION,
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


def test_direct_atl_animations_export_generic_temporal_metadata() -> None:
    assert "def _ce_atl_animation(d):" in HOOK_RPY
    assert '"representative_sources": representative_sources' in HOOK_RPY
    assert "animation = _ce_atl_animation(disp)" in HOOK_RPY
    assert 'rec["animation"] = animation' in HOOK_RPY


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
    from converter.composite.playthrough import generated_playthrough_hook_text
    from converter.composite.runtime_export import generated_hook_text

    def _python_body(hook: str) -> str:
        # Ren'Py compiles the `init 999 python hide:` block: drop the header
        # lines and dedent one level after all host-side code is injected.
        lines = hook.split("\n")
        start = next(i for i, line in enumerate(lines) if line and line[0] in " \t")
        return "\n".join(
            line.removeprefix("    ") for line in lines[start:]
        )

    compile(_python_body(generated_hook_text()), "export_hook", "exec")
    compile(
        _python_body(generated_playthrough_hook_text()),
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
    assert "_pair_key = (" in body
    assert "_ce_carried_pairs.add(_pair_key)" in body
    assert "len(_snap) >= _ce_start_vm_size[0]" in body
    assert "sorted((k, repr(v)) for k, v in (_acc or {}).items())" in body


def test_carried_sites_deduped_by_full_store() -> None:
    """The album's show sites carry each replay's leftovers; deduping them
    by what the screen DRAWS kept 2 of 446 stores and the photo viewer
    resolved its states from store defaults."""
    assert "screen_carry_sites" in HOOK_RPY
    # The carry key is the interned full-store fingerprint (identical
    # string to the old per-site repr; the snapshot itself is interned by
    # the state's Zobrist digest).
    assert '_cke = ("carry:" + _sp[0], _snap_fp)' in HOOK_RPY
    assert "_ce_interned_snap(st[5], st[2])" in HOOK_RPY
    body = HOOK_RPY.split("def _ce_record_screen_states(", 1)[1].split(
        "def _ce_apply_assignments(", 1
    )[0]
    assert body.count("carry_key = repr(sorted(snap.items()))") == 1
    assert '("carry:" + snm, carry_key) not in _ce_carry_seen' in body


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
    # The scan is decided from precomputed per-var grounding counts
    # (O(sites × vars)), not a per-site sibling rescan: at least two
    # siblings, every sibling grounding the dim, none holding the default.
    assert "len(_site_ground) >= 3" in body
    assert "_ground_count.get(_v2, 0) != len(" in body
    assert "_default_equal.get(_v2, 0)" in body
    assert "_unknown_dims.append(_v2)" in body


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


def test_screen_actions_evaluate_parser_ast_keywords() -> None:
    """Ren'Py parses screen-language keyword values into PARSER AST nodes.

    The old `isinstance(expr, str)` test skipped every action, so the
    guard-aware static scan registered NOTHING and every click transition
    came from the evaluated widget tree — which carries no branch context.
    The photo UI's cock button (guarded by `emXS1Stage == 4`) was then
    applied at every stage, rendering Emma with a penis sprite over her
    clothed stage.
    """
    body = HOOK_RPY.split("def _ce_screen_action_value(expr, node=None):", 1)[
        1
    ].split("def _ce_scan_screen_actions(", 1)[0]
    assert "_ccache.ast_eval(expr)" in body
    assert "_slast.compile_expr(loc, py_node)" in body
    assert "renpy.python.py_eval_bytecode(code)" in body
    scan = HOOK_RPY.split("def _ce_scan_screen_actions(", 1)[1].split(
        "def _ce_action_group(", 1
    )[0]
    assert "act = _ce_screen_action_value(pair[1], node)" in scan
    assert "if not isinstance(expr, str):" not in scan


def test_evaluated_actions_inherit_guards_by_exact_signature() -> None:
    """Two buttons can set the same variables to different values under
    different conditions (Emma's photo UI: the arm button sets stage 2..5,
    the cock button sets penis 1/2). Matching only the variable set left
    every one of them unguarded."""
    body = HOOK_RPY.split("def _ce_register_action(", 1)[1].split(
        "def _ce_collect_actions(", 1
    )[0]
    assert "== _sig" in body
    assert "if _cands and all(_c == _cands[0] for _c in _cands):" in body
    assert body.index("if _sig in _seen:") < body.index("_cands = [")


def test_persistent_guard_references_are_cached() -> None:
    body = HOOK_RPY.split("def _ce_persistent_refs(cond):", 1)[1].split(
        "class _CePersistentView", 1
    )[0]
    assert "_ce_persistent_refs_cache" in body
    assert "refs = tuple(_ce_persistent_re.findall(key))" in body


def test_assignment_plans_cache_only_static_work() -> None:
    plan = HOOK_RPY.split("def _ce_assignment_plan(n):", 1)[1].split(
        "def _ce_apply_assignments(", 1
    )[0]
    apply = HOOK_RPY.split("def _ce_apply_assignments(", 1)[1].split(
        "def _ce_snap_fp(", 1
    )[0]
    assert "_ce_assignment_plan_cache" in plan
    assert "renpy.python.py_eval" in plan
    # The plan is fetched exactly once and the apply loop consumes the
    # hoisted result; an empty plan short-circuits before the vm copy.
    assert "_plan = _ce_assignment_plan(n)" in apply
    assert "for entry in _plan:" in apply
    assert "if not _plan:" in apply
    assert "src.splitlines()" not in apply
    assert "_ce_random_candidates(_rhs)" in apply
    assert "_ce_eval_assign(_var, _op, _rhs, vm)" in apply


def test_trail_atoms_are_cached_per_ast_node() -> None:
    body = HOOK_RPY.split("def _ce_trail_atom(n):", 1)[1].split(
        "defaults_applied = 0", 1
    )[0]
    assert "_ce_trail_atom_cache" in body
    assert "trail0[-13:] + (_ce_trail_atom(node),)" in body


def test_carried_seed_requires_the_button_to_be_on_screen() -> None:
    """A button that only exists under `if photoUIActive:` cannot be
    clicked where that condition fails, so the store the click carries
    must come from a site where the button was actually on screen."""
    body = HOOK_RPY.split("def _ce_seed_carried():", 1)[1].split(
        "def _ce_seed_carried_fallback():", 1
    )[0]
    assert "if _guards and not _ce_click_guards_hold(_guards, _snap):" in body
    assert "_ce_collect_jump(act, screen_name, acc, guards)" in HOOK_RPY
    # A persistent gate is a PROGRESS gate: it opens when the player
    # reaches the scene that sets it, so it must not veto the carry.
    assert "def _ce_click_guards_hold(guards, site_vals):" in HOOK_RPY
    assert "_pvals[_p] = True" in HOOK_RPY


def test_carried_seed_drops_scene_owned_residue() -> None:
    """A fresh replay is not another variant of an earlier viewing.

    emGropeReplay produces emXS1Penis 1/2 in its own script. Carrying those
    values into its opening stage-2/3 renders therefore adds residual
    session state, not a new scene-authored composite. Values the target
    never produces must remain carried, and the click's own assignments
    always win.
    """
    body = HOOK_RPY.split("def _ce_seed_carried():", 1)[1].split(
        "def _ce_seed_carried_fallback():", 1
    )[0]
    assert "_owned = _ce_label_assigns(_tgt)" in body
    assert "if (_rv, repr(_rval)) not in _owned:" in body
    assert "del _vm[_rv]" in body
    assert "if _rv in (_acc or {}):" in body
    assert "_vm[_av] = frozenset([_avv])" in body
    assigns = HOOK_RPY.split("def _ce_label_assigns(lname):", 1)[1].split(
        "def _ce_seed_carried():", 1
    )[0]
    assert "out.add((m.group(1), repr(val)))" in assigns
    assert 'if cls == "Label":' in assigns


def test_click_into_the_branch_must_keep_the_button_on_screen() -> None:
    """A click that ENABLES a button must leave the player where that
    button is still on screen.

    Emma's photo UI: the cock button needs `emXS1Stage == 4` AND
    `emXS1Penis == 0`. At stage 4 with penis 1 the cock button shows the
    "penis = 2" action instead. The resolver used the arm button (stage
    4 -> 5, penis 0) to satisfy `emXS1Penis == 0` — but that click moves
    the player OUT of the cock button's branch, so the resulting state
    (stage 5 with a penis sprite) is unreachable.
    """
    body = HOOK_RPY.split("def _ce_guards_resolve(", 1)[1].split(
        "def _ce_candidate_value(", 1
    )[0]
    assert "_ce_guard_chain_holds(guards, _cand_env, relevant)" in body
    assert "_cand_env.update(_pv)" in body
    chain = HOOK_RPY.split("def _ce_guard_chain_holds(", 1)[1].split(
        "def _ce_click_guards_hold(", 1
    )[0]
    assert "for cond in guards or ():" in chain
    assert "return False" in chain


def test_inventory_threshold_does_not_veto_action_grounded_visual_state() -> None:
    """A resource count may vary by playthrough; visual guards may not.

    The sex-UI arrow first opens the panel, then its potion action requires
    `potionWhoreMakeup >= 1 and makeupPotionActive == False`. Rejecting the
    whole conjunction merely because makeup is a rendering variable hid every
    makeup layer. The same exception must not bypass a contradictory visual
    guard or a threshold over a rendering variable.
    """
    import re

    start = HOOK_RPY.index("    _ce_inventory_guard_plan_cache: dict = {}")
    end = HOOK_RPY.index("    def _ce_candidate_value(", start)
    source = "\n".join(
        line.removeprefix("    ") for line in HOOK_RPY[start:end].splitlines()
    )

    def cond_vars(cond):
        names = re.findall(r"[A-Za-z_]\w*", cond)
        return tuple(
            dict.fromkeys(
                name
                for name in names
                if name not in {"and", "or", "not", "True", "False", "None"}
            )
        )

    def guard_env(_cond, site_vals):
        return {
            name: values[0]
            for name, values in site_vals.items()
            if values
        }

    def guard_eval(cond, env):
        try:
            return bool(eval(cond, {"__builtins__": {}}, env))
        except Exception:  # noqa: BLE001 - mirrors the hook's unjudgeable guard
            return None

    namespace = {
        "_ce_cond_vars_all": cond_vars,
        "_ce_guard_env": guard_env,
        "_ce_guard_eval": guard_eval,
        "_ce_persistent_refs": lambda _cond: (),
        "_ce_persistent_assigned": set(),
    }
    exec(source, namespace)  # noqa: S102
    resolve = namespace["_ce_guards_resolve"]
    guards = (
        "sexUIActive == 2",
        "potionWhoreMakeup >= 1 and makeupPotionActive == False",
    )
    site = {
        "sexUIActive": (1,),
        "potionWhoreMakeup": (0,),
        "makeupPotionActive": (False,),
    }
    pool = [({"sexUIActive": 2}, ("sexUIActive <= 1",))]
    relevant = {"makeupPotionActive"}

    assert resolve(guards, site, pool, relevant) == (True, {})

    makeup_already_active = dict(site, makeupPotionActive=(True,))
    assert resolve(guards[1:], makeup_already_active, [], relevant) == (
        False,
        {},
    )
    assert resolve(
        ("emXS1Stage >= 4 and emXS1Penis == 0",),
        {"emXS1Stage": (3,), "emXS1Penis": (0,)},
        [],
        {"emXS1Stage", "emXS1Penis"},
    ) == (False, {})


def test_screen_metadata_excludes_nonrendering_action_side_effects() -> None:
    """A potion's inventory decrement is not a target-state visual dimension."""
    body = HOOK_RPY.split("visible_combo = {", 1)[1].split(
        "states.append(entry)", 1
    )[0]
    assert "if var in rel_vars" in body
    assert "sorted(visible_combo.items())" in body
    assert "for var in visible_combo" in body
    assert "repr(visible_combo[var])" in body
    assert "sorted(combo.items())" not in body
    assert "repr(combo[var])" not in body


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


def test_defaults_states_carry_grounding_field() -> None:
    """Downstream must be able to refuse a defaults-resolved state: the
    four-arm Samantha phantoms were published under plain attribute names
    because nothing distinguished them from site-grounded states."""
    assert 'grounding="defaults"' in HOOK_RPY
    assert '"grounding": grounding,' in HOOK_RPY


def test_site_states_are_marked_grounded() -> None:
    assert 'grounding="site",' in HOOK_RPY


def _p011_body() -> str:
    return HOOK_RPY.split("Phase P0.11", 1)[1].split(
        "states, _pg_dropped = progress_gate_filter(states)", 1
    )[0]


def test_defaults_superseded_by_grounded_superset() -> None:
    """A defaults-resolved state whose attribute set is covered by a
    site-grounded state is a phantom and is dropped."""
    body = _p011_body()
    assert 'issuperset(_attrs)' in body
    assert '"defaults_states_suppressed"' in body
    assert '"suppressed_defaults_samples"' in body
    assert 'reason": "grounded-superset"' in body


def test_suppression_keeps_base_and_unresolved_states() -> None:
    """Only non-empty attribute sets are suppressed (the game-start base
    state is the completeness gate's baseline), and unresolved records
    (renderable=False) are never dropped."""
    body = _p011_body()
    assert "and _attrs" in body
    assert '_st.get("renderable", True)' in body


def test_same_visual_stack_phantoms_are_dropped() -> None:
    """Two attribute sets can resolve to the identical wrong image (different
    group layers, same sources/order); if one is proven phantom, the other
    must not keep the file alive."""
    body = _p011_body()
    assert "_ce_visual_fp" in body
    assert 'reason": "same-visual-stack"' in body


def test_grounded_cover_must_be_complete() -> None:
    """A partial or unresolved grounded state cannot vouch for a defaults
    state's attribute set."""
    body = _p011_body()
    assert '_st.get("coverage") == "runtime-resolved"' in body
    assert '_st.get("grounding") == "site"' in body


def test_alias_regex_accepts_trailing_comments() -> None:
    """`$ amberBra = amberDefaultBra  # Amber bra` must resolve as an alias;
    the un-annotated regex fell through to the opaque branch and poisoned
    the variable with UNKNOWN after every reset label."""
    assert r'(?:#.*)?$' in HOOK_RPY


def test_random_rhs_enumerates_bounded_candidates() -> None:
    """`renpy.random.randint(1, 3)` is unknowable for one playthrough, but
    every value in the range is a state a real playthrough reaches."""
    assert "_ce_random_candidates" in HOOK_RPY
    assert r"renpy\.random\.randint" in HOOK_RPY
    assert r"renpy\.random\.choice" in HOOK_RPY
    body = HOOK_RPY.split("def _ce_random_candidates", 1)[1].split(
        "ctx_images = renpy.game.context().images", 1
    )[0]
    # Bounded: a huge range must stay UNKNOWN, not explode the state space.
    assert "hi - lo <= 16" in body
    assert "len(seq) <= 8" in body


def test_random_candidates_wire_into_assignments() -> None:
    body = HOOK_RPY.split("_kind, _var, _op, _rhs = entry", 1)[1].split(
        "new_zero_run = set(zero_run)", 1
    )[0]
    assert "_ce_random_candidates(_rhs) if _op == \"=\" else None" in body
    assert "frozenset(_cands)" in body


def test_site_pass_expands_random_candidates() -> None:
    """One base combo per candidate combination, bounded; overflow keeps the
    first candidate of every choice dim and is counted."""
    body = HOOK_RPY.split("per_dim_choices: dict = {}", 1)[1].split(
        "for _citem in combo_list:", 1
    )[0]
    assert "_n > 8" in body
    assert '"random_candidates_truncated"' in body
    assert "_ce_max" not in body.lower().split("_n > 8")[0][-200:]


def _pt_click_body() -> str:
    from converter.composite.playthrough import PLAYTHROUGH_HOOK_RPY

    return PLAYTHROUGH_HOOK_RPY.split("cands = []", 1)[1].split(
        "except renpy.game.JumpOutException:", 1
    )[0]


def test_playthrough_bypass_enumerates_showing_screens() -> None:
    """`renpy.current_screen()` is only valid inside a screen's update; from
    the periodic callback it is None or stale, which made the whole
    clickable-screen bypass dead code (the intro bus stalled forever)."""
    body = _pt_click_body()
    assert 'renpy.get_showing_tags("screens", sort=True)' in body
    assert "renpy.get_screen(_nm)" in body
    assert "_cs0 = renpy.current_screen()" in body


def test_playthrough_retry_after_new_state() -> None:
    """Each action gets three blind tries (all re-opened whenever a new
    visual state is captured): the story advances by re-clicking the same
    hotspot, and one-try-only trapped the player on fully-explored
    screens."""
    body = _pt_click_body()
    assert 'skey = (sname, marker)' in body
    assert '_st["tries"].get(skey, 0) >= 3' in body
    assert '_st["tries"] = {}' in body


def test_playthrough_stall_needs_grace_window() -> None:
    """A full rotation without new states must not finish immediately — a
    store-side click can unlock visuals a moment later — but ~15 s of
    unproductive frames is a dead end."""
    body = _pt_click_body()
    assert "stalled_screens.append(sname)" in body
    assert '"no-progress"' in body
    assert "stall_ticks" in body
    assert ">= 1800" in body


def test_playthrough_persistence_guard_removed() -> None:
    """The 60-visit guard killed productive camp exploration (interactUI
    legitimately persists across hotspot clicks); the capture-stall guard
    and the no-progress grace window are the stop criteria."""
    body = _pt_full_body()
    assert "screen_visits" not in body


def test_playthrough_nested_layered_witnesses_use_local_components() -> None:
    """A nested hover sprite is witnessed without its parent Drag offset."""
    from types import SimpleNamespace

    from converter.composite.playthrough import PLAYTHROUGH_HOOK_RPY

    start = PLAYTHROUGH_HOOK_RPY.index("    def _ce_collect_nested_layered")
    end = PLAYTHROUGH_HOOK_RPY.index("    def _ce_effective_store", start)
    source = PLAYTHROUGH_HOOK_RPY[start:end]
    source = "\n".join(line[4:] for line in source.splitlines())

    class LayeredImage:
        def __init__(self, components):
            self.components = components
            self.children = []
            self.child = None

    class MultiBox:
        def __init__(self, components):
            self.components = components
            self.children = []
            self.child = None

    class Image:
        def __init__(self):
            self.children = []
            self.child = None

    class ImageReference:
        def __init__(self, name, target):
            self.name = name
            self.target = target
            self.children = []
            self.child = None

        def find_target(self):
            return None

    class Container:
        child = None

        def __init__(self, *children):
            self.children = list(children)

    class Style:
        def __init__(self, child):
            self.child = child

    class Drag:
        def __init__(self, style_child):
            self.children = []
            self.child = None
            self.style = Style(style_child)

    def walk_live(displayable, _depth, components):
        if isinstance(displayable, (LayeredImage, MultiBox)):
            components.extend(displayable.components)

    definition = LayeredImage([])
    namespace = {
        "_CE_LIST": list,
        "_CE_TUPLE": tuple,
        "_MAX_DEPTH": 14,
        "_st": {"depth_truncated": False},
        "_ce_walk_live": walk_live,
        "renpy": SimpleNamespace(
            display=SimpleNamespace(
                image=SimpleNamespace(
                    images={("acorn1Graphic",): definition},
                )
            )
        ),
    }
    exec(source, namespace)  # noqa: S102
    hover = [{"source": "bgs/home/alchemy/acorn1-hover.png", "x": 0, "y": 0}]
    root = Container(
        Drag(ImageReference(("acorn1Graphic",), MultiBox(hover))),
        ImageReference("bgs/home/alchemy/acorn1.png", Image()),
    )
    found = []
    namespace["_ce_collect_nested_layered"](root, 0, found)

    assert found == [("acorn1Graphic", hover)]
    assert "_ce_snapshot_nested_layered(root, name)" in PLAYTHROUGH_HOOK_RPY
    assert '"nested_of": parent' in PLAYTHROUGH_HOOK_RPY


def test_capture_wrappers_mark_only_new_control_subtree_components() -> None:
    """Control provenance is occurrence-based and leaves prior static art alone."""
    from converter.composite.playthrough import PLAYTHROUGH_HOOK_RPY

    start = PLAYTHROUGH_HOOK_RPY.index("    def _ce_walk_live(d, depth, comps):")
    end = PLAYTHROUGH_HOOK_RPY.index("    def _ce_collect_nested_layered", start)
    source = "\n".join(
        line[4:] for line in PLAYTHROUGH_HOOK_RPY[start:end].splitlines()
    )

    def walk_impl(displayable, _depth, components):
        components.append({"source": "chars/item.png", "kind": "file"})

    namespace = {
        "_ce_walk_live_impl": walk_impl,
        "_CE_LIST": list,
        "_CE_TUPLE": tuple,
    }
    exec(source, namespace)  # noqa: S102
    walk = namespace["_ce_walk_live"]
    drag = type("Drag", (), {})()
    components = [{"source": "bgs/static.png", "kind": "file"}]
    walk(drag, 0, components)

    assert "interactive" not in components[0]
    assert components[1]["interactive"] is True
    assert components[1]["control_kind"] == "Drag"

    reference = type("ImageReference", (), {"name": ("itemGraphic",)})()
    walk(reference, 0, components)
    assert components[-1]["nested_image"] == "itemGraphic"
    assert "interactive" not in components[-1]


def test_playthrough_hook_still_compiles() -> None:
    from converter.composite.playthrough import PLAYTHROUGH_HOOK_RPY

    lines = PLAYTHROUGH_HOOK_RPY.replace(
        "@@GUI_SCREEN_NAMES@@", "('sub', 'stituted')"
    ).split("\n")
    start = next(i for i, line in enumerate(lines) if line and line[0] in " \t")
    body = "\n".join(line.removeprefix("    ") for line in lines[start:])
    compile(body, "playthrough_hook", "exec")


def _pt_full_body() -> str:
    from converter.composite.playthrough import PLAYTHROUGH_HOOK_RPY

    return PLAYTHROUGH_HOOK_RPY


def test_playthrough_action_key_is_semantic_not_address() -> None:
    """`repr(<store.Jump object at 0x...>)` embeds the instance address,
    which changes on every re-render; a tried-set keyed on it never filled
    and the bypass re-clicked the same actions forever."""
    body = _pt_full_body()
    assert "def _ce_action_key" in body
    click = _pt_click_body()
    assert "repr(getattr(w" not in click
    assert "_ce_action_key(getattr(w" in click
    key = body.split("def _ce_action_key", 1)[1].split("def _ce_collect_actions", 1)[0]
    assert '"label", "target", "name", "screen", "var"' in key
    assert "0x" not in key


def test_playthrough_snapshots_every_tick() -> None:
    """The camp loop recorded 2,593 clicks and zero states because
    snapshots only ran on no-click ticks; snapshot first, every tick."""
    body = _pt_full_body()
    section = body.split("# --- Clickable-screen bypass", 1)[1]
    head = section[:400]
    assert "_ce_snapshot_tags()" in head


def test_playthrough_capture_stall_guard() -> None:
    """A wander that stops producing new visual states must end by budget,
    not run to the wall clock."""
    body = _pt_full_body()
    assert '"no-new-states"' in body
    assert '_st["last_new_fp_at"] = _st["n"]' in body
    assert '>= 150' in body



def test_phase2_start_walk_seeds_game_start_store() -> None:
    """The engine applies every `default` at init, so a variable the walked
    path never assigns HOLDS ITS DEFAULT at every later program point. The
    empty phase-2 seed made the clear-the-CG leftovers mark exactly these
    dims UNKNOWN (124 never-rendered states)."""
    body = HOOK_RPY.split("start0 = _ce_start_node", 1)[1].split(
        "_ce_budget[0] += _ce_walk_budget", 1
    )[0]
    assert "defaults_seeded" in body
    assert "if _vn3 in _ce_tracked_vars" in body
    assert "_ce_snapshot(_ce_start_vm" in body


def test_phase1_label_seeds_stay_fresh() -> None:
    """Only the `start` walk may enter with the default store. A fresh
    phase-1 label seed holding defaults would fabricate stacks for labels
    whose real entry store differs (the q1cg3 leftover class)."""
    body = HOOK_RPY.split("def _ce_seed_all_labels():", 1)[1].split(
        "def _ce_seed_carried():", 1
    )[0]
    assert "_ce_empty_state()" in body
    assert "_default_vals" not in body


def test_carried_seeding_reruns_after_phase2() -> None:
    """Click-only labels were seeded from FRESH phase-1 screen stores, so
    their jump chains inherited stores without the game-start defaults.
    The carried seeding now runs entirely AFTER phase 2 (the grounding
    marker is only meaningful once the start-store walk has grounded the
    tracked defaults — the pre-phase-2 carries fabricated thin states:
    ghXS1 rendered without its body)."""
    body = HOOK_RPY.split("start0 = _ce_start_node", 1)[1].split(
        '_ce_walk_stats["elapsed_s"]', 1
    )[0]
    assert "_ce_seed_carried()" in body
    assert "_ce_seed_carried_fallback()" in body
    assert '"carried_total_cap_exceeded"' in HOOK_RPY
    assert "len(_snap) >= _ce_start_vm_size[0]" in HOOK_RPY
    assert "_pair_key = (" in HOOK_RPY
    # The pre-phase-2 carried phase is GONE: no seeding CALL before the
    # start-store enqueue (the function definition itself remains).
    pre = HOOK_RPY.split("start0 = _ce_start_node", 1)[0]
    assert "_ce_seed_carried()" not in pre.replace(
        "def _ce_seed_carried():", ""
    )


def test_phase2_seed_enters_carried_claim_namespace() -> None:
    """The per-context claim cap is 4 and phase 1's fresh arrivals had
    filled every slot; a plain enqueue let the first phase-2 node reject
    the whole seeded walk. The seed must carry its own claim namespace."""
    body = HOOK_RPY.split("start0 = _ce_start_node", 1)[1].split(
        "_ce_budget[0] += _ce_walk_budget", 1
    )[0]
    assert '("start-store",)' in body


def test_ambient_animation_frames_do_not_count_as_progress() -> None:
    """Butterfly/lake-FX ATL frames produced 471 'new' states, which
    perpetually re-opened the click tried-set and defeated the stall
    guards (922 clicks on one HUD button). Per-tag captures are capped and
    only a tag's first captures count as progress."""
    body = _pt_full_body()
    assert '"tag_counts"' in body
    assert "RENPY_EXPORT_TAG_STATE_CAP" in body
    assert ">= _TAG_STATE_CAP:" in body
    assert '"capture_truncated": bool(' in body
    assert '"candidates_truncated": action_truncated[0]' in body
    assert "<= 8:" in body


def test_playthrough_state_schema_is_completely_initialized() -> None:
    """Every ``_st[...]`` key the playthrough hook touches must be
    initialized in the ``_st`` literal: ``tag_counts`` was missing and the
    FIRST new showing tag raised KeyError — 0 states captured, three runs
    in a row (~110 s each capturing nothing)."""
    import re

    body = _pt_full_body()
    accessed = set(re.findall(r'_st\["([a-z_]+)"\]', body))
    accessed |= set(re.findall(r'_st\.get\("([a-z_]+)"', body))
    # Brace-counted extraction: the literal contains a nested dict.
    start = body.index("_st = {")
    depth = 0
    end = len(body)
    for i in range(start, len(body)):
        if body[i] == "{":
            depth += 1
        elif body[i] == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    initialized = set(re.findall(r'"([a-z_]+)":', body[start:end]))
    missing = sorted(accessed - initialized)
    assert missing == [], f"uninitialized _st keys: {missing}"


def test_screen_sites_dedupe_includes_grounding_marker() -> None:
    """The screen fingerprint covers only the screen's rendering variables,
    which are often identical between a fresh phase-1 snapshot and a
    game-start-seeded phase-2 snapshot; deduping on it alone hid the
    grounded store from the screen resolver (the XXX-scene screens stayed
    unresolved)."""
    body = HOOK_RPY.split("_skey = (", 1)[1].split(
        "_cke = (", 1
    )[0]
    assert "_ce_screen_fp(_sp[0], _snap)" in body
    assert "len(_snap) >= _ce_start_vm_size[0]" in body


def test_carried_seeds_strip_unknown_values() -> None:
    """A clear-the-CG leftover marked UNKNOWN in the original scene's store
    poisons every site snapshot it flows through (scene -> photo album ->
    replay carries). UNKNOWN is not information: the carried store must
    drop it so the replay's own assignments can ground the variable."""
    body = HOOK_RPY.split("def _ce_seed_carried():", 1)[1].split(
        "def _ce_seed_carried_fallback():", 1
    )[0]
    assert "any(v is _CE_UNKNOWN for v in _rvals)" in body
    assert '"carried_unknown_dropped"' in body


def test_cli_defaults_match_the_runtime_pipeline() -> None:
    """The validated configuration is the default: runtime render + clean +
    GUI filter all + playthrough capture, and the introspect timeout tracks
    runtime_export.DEFAULT_TIMEOUT_S so the budgets cannot drift."""
    import inspect

    from typer.models import OptionInfo

    from converter.composite.__main__ import main
    from converter.composite.runtime_export import DEFAULT_TIMEOUT_S

    sig = inspect.signature(main)

    def _default(name: str) -> object:
        d = sig.parameters[name].default
        return d.default if isinstance(d, OptionInfo) else d

    assert _default("mode") == "both"
    assert _default("clean") is True
    assert _default("gui_filter") == "all"
    assert _default("playthrough") is True
    assert _default("introspect_timeout") == DEFAULT_TIMEOUT_S
    assert _default("introspection_shard") is None


def test_hook_collects_art_guards_for_the_review() -> None:
    """The art-gap detector needs each screen's condition structure: the
    hook statically maps every `add`'s art file to its if/showif guards,
    parsed into simple atoms, and the host review consumes the result."""
    assert "def _ce_art_literal(expr, out):" in HOOK_RPY
    assert "def _ce_guard_atoms(cond):" in HOOK_RPY
    assert "def _ce_collect_art_guards(root):" in HOOK_RPY
    assert 'getattr(node, "name", "") in ("add", "image")' in HOOK_RPY
    assert 'rec["art_guards"] = _art_guards' in HOOK_RPY
    # A new hook capability ships with a new hook version marker.
    assert HOOK_VERSION == "v11.10-truncation-honesty"


def test_say_branch_installs_path_state_before_attribute_mutation() -> None:
    """The worklist interleaves paths: apply_attributes merges against the
    SHARED container, so a Say that does not install its own path state
    computes cumulative attributes from the previously processed path's
    shows (a chimera source across ~24k dialogue nodes)."""
    body = HOOK_RPY.split('elif cls in ("Say", "TranslateSay"):', 1)[1].split(
        'elif cls == "ShowLayer":', 1
    )[0]
    assert body.index("_ce_install(st)") < body.index("_ce_record_say(")


def test_follow_jump_reads_action_label_not_only_ast_target() -> None:
    """Screen-action Jump/Call objects carry `.label` (00action_control);
    only the AST nodes carry `.target`. The transition collector passes
    ACTION objects, so reading only `.target` made the fold silently
    no-op for every widget jump."""
    body = HOOK_RPY.split("def _ce_follow_jump(act, acc, depth=0):", 1)[
        1
    ].split("hops = 0", 1)[0]
    assert 'getattr(act, "label", None)' in body
    assert 'or getattr(act, "target", None)' in body


def test_final_meta_partial_is_derived_from_a_coverage_block() -> None:
    """`partial: False` was hardcoded: a run with 16k capped carried seeds
    and 1,217 per-site cap hits reported complete coverage. The final meta
    must derive `partial` from an enumerated coverage block."""
    body = HOOK_RPY.split('"partial": _partial,', 1)[0]
    for flag in (
        '"walk_step_budget_exceeded"',
        '"walk_time_budget_exceeded"',
        '"walk_driver_error"',
        '"carried_total_cap_exceeded"',
        '"carried_site_cap_hits"',
        '"state_budget_combos_truncated"',
    ):
        assert flag in body, f"coverage block missing {flag}"
    tail = HOOK_RPY.split('"partial": _partial,', 1)[1][:2000]
    assert '"coverage": _coverage' in tail


def test_walk_instrumentation_is_self_benchmarking() -> None:
    """The final meta carries the walk's hot-path counters (guard-eval and
    fingerprint time, max trail/queue lengths, peak RSS) so optimization
    comparisons never need extra tooling."""
    for key in (
        '"walk_guard_eval_s"',
        '"walk_state_fp_s"',
        '"walk_carried_seed_s"',
        '"walk_max_trail_len"',
        '"walk_max_queue_len"',
        '"walk_queue_released"',
        '"peak_rss_mb"',
    ):
        assert key in HOOK_RPY
    assert "RENPY_EXPORT_PROFILE" in HOOK_RPY
    # cProfile is unavailable in Ren'Py's bundled Python (no _lsprof);
    # the opt-in profiler is a sys._current_frames sampler.
    assert "_current_frames" in HOOK_RPY
    assert "walk_max_vm_size" in HOOK_RPY
    assert "walk_avg_vm_size" in HOOK_RPY


def test_walk_trail_is_bounded_to_emitted_provenance() -> None:
    """Only trail[-14:] is ever read; appending to an unbounded tuple copied
    the whole trail on every step of every path (quadratic over long
    labels)."""
    body = HOOK_RPY.split("def _ce_trail_atom(n):", 1)[1][:700]
    assert "n.__class__.__name__" in body
    assert "node_trail = trail0[-13:] + (_ce_trail_atom(node),)" in HOOK_RPY


def test_processed_queue_prefix_is_released() -> None:
    """3.3M processed items (state + call stack + trail each) stayed
    referenced until the walk ended; the drain now releases the prefix."""
    body = HOOK_RPY.split("if _ce_qi_holder[0] >= 262144:", 1)[1][:700]
    assert "del _ce_queue" in body


def test_walk_cond_projects_only_condition_variables() -> None:
    """The old _ce_walk_cond canonicalized the ENTIRE path store per
    evaluation; _ce_guard_env reads the map only through
    _ce_cond_vars_all(cond), so the projection is semantics-preserving."""
    body = HOOK_RPY.split("def _ce_walk_cond(cond, vm):", 1)[1].split(
        "def _ce_guard_env", 1
    )[0]
    assert "_store.get(_v)" in body
    assert "for _v, s in (vm or {}).items()" not in body
    # The projection must include the persistent.X keys: _ce_guard_env reads
    # them via site_vals.get("persistent." + name), which the identifier
    # scan never yields - omitting them replaced path-persistent truth with
    # declared defaults and collapsed the walk (91k sites -> 24k).
    assert '_ce_persistent_refs(cond)' in body
    assert '"persistent." + _p' in body


def test_hook_helpers_called_are_defined() -> None:
    """The timing-wrapper edit consumed the `def _ce_cond_vars_all` line:
    its body became another function's, the name was undefined at every
    call site, and 224 layered-image defs failed with NameError — while
    the compile test stayed green (valid syntax, broken semantics). Every
    _ce_* helper the hook CALLS must be DEFINED."""
    import re

    body = HOOK_RPY.split("init 999 python hide:", 1)[1]
    called = set(re.findall(r"\b(_ce_[a-z_]+)\(", body))
    defined = set(re.findall(r"def (_ce_[a-z_]+)\(", body))
    missing = sorted(called - defined)
    assert missing == [], f"hook helpers called but never defined: {missing}"


def test_carried_pair_claimed_only_when_enqueued() -> None:
    """The pair key was added BEFORE the cap checks: a cap-rejected pair
    was burned — never re-seedable by a later fixed-point pass even though
    nothing was seeded for it. And _seen_proj (grounding-blind, per-pass)
    blocked a GROUNDED site twin behind a fresh one; the grounding-aware
    pair key subsumes it."""
    # The mechanism must be gone (an explanatory comment may keep the name).
    assert "_seen_proj.add" not in HOOK_RPY
    assert "_seen_proj: set" not in HOOK_RPY
    body = HOOK_RPY.split("def _ce_seed_pair(", 1)[1].split(
        "def _ce_seed_carried_fallback", 1
    )[0]
    claim_at = body.index("_ce_carried_pairs.add(_pair_key)")
    total_cap_at = body.index('"carried_total_cap_exceeded"')
    site_cap_at = body.index('"carried_site_cap_hits"')
    assert total_cap_at < claim_at
    assert site_cap_at < claim_at


def test_carry_index_and_guards_are_cached() -> None:
    """Carried-seed discovery indexed by label (the projection scan was
    O(every site of every screen) per pair per pass) with the projection
    cached per (target, assignments, site census), and the guard veto
    cached by the guard plus the site values it reads — preserving the
    knowledge rule (a guard whose variables the site does not know is not
    a veto)."""
    assert "_ce_carry_sites_by_label" in HOOK_RPY
    assert "_ce_rel_cache" in HOOK_RPY
    assert "_ce_click_guard_cache" in HOOK_RPY
    body = HOOK_RPY.split("def _ce_guard_veto(cond, site_vals):", 1)[1][:600]
    assert "len(_known) == len(_gvars)" in body


def test_hook_states_are_built_by_the_constructor() -> None:
    """The state tuple's arity is a shared contract (its fingerprint is the
    sixth field): one hand-built 5-tuple in the If-assumption path crashed
    the walk on its first claim with IndexError. Every st construction must
    go through _ce_mkstate/_ce_snapshot."""
    import re

    body = HOOK_RPY
    # Every assignment of a parenthesised state-like tuple to st/_st_use
    # must route through the constructors.
    offenders = [
        m.group(0)
        for m in re.finditer(r"(?:st|_st_use) = \((?!_ce_)", body)
    ]
    assert offenders == [], f"hand-built state tuples: {offenders}"


def test_game_local_saves_are_isolated_and_restored(tmp_path: Path) -> None:
    """A CLI savedir does not stop MultiLocation from touching game/saves;
    engine runners must move that directory aside and restore the original."""
    from converter.composite.runtime_export import (
        isolate_game_saves,
        restore_game_saves,
    )

    gamedir = tmp_path / "game"
    saves = gamedir / "saves"
    saves.mkdir(parents=True)
    persistent = saves / "persistent"
    persistent.write_bytes(b"original")
    holding = tmp_path / "holding"
    holding.mkdir()

    moved = isolate_game_saves(gamedir, holding)
    assert moved is not None
    assert not saves.exists()
    assert (holding / "game_saves" / "persistent").read_bytes() == b"original"

    # A worker re-creates game/saves during the run; only that leftover may go.
    saves.mkdir()
    (saves / "worker").write_bytes(b"fixture")
    removed = restore_game_saves(moved)
    assert removed is True
    assert (saves / "persistent").read_bytes() == b"original"
    assert not (saves / "worker").exists()

    assert isolate_game_saves(gamedir / "missing", holding) is None
    assert restore_game_saves(None) is False


def test_engine_runners_isolate_game_local_saves() -> None:
    from converter.composite.playthrough import run_playthrough
    from converter.composite.runtime_export import run_introspection

    for path in (run_playthrough.__code__.co_filename, run_introspection.__code__.co_filename):
        source = Path(path).read_text(encoding="utf-8")
        assert "isolate_game_saves(" in source
        assert "restore_game_saves(" in source


def test_introspect_cache_key_covers_the_exact_hook_body() -> None:
    """A code change with an unchanged hand-written HOOK_VERSION must change
    the cache key; otherwise stale shards can masquerade as fresh output."""
    import hashlib

    from converter.composite.runtime_export import (
        HOOK_RPY,
        HOOK_VERSION,
        generated_hook_text,
        hook_content_hash,
    )

    expected = hashlib.sha256(generated_hook_text().encode("utf-8")).hexdigest()
    assert hook_content_hash() == expected
    assert HOOK_VERSION in generated_hook_text()
    assert "@@HOOK_VERSION@@" not in generated_hook_text()
    assert "@@GUI_SCREEN_NAMES@@" not in generated_hook_text()
    # A one-byte hook edit cannot share the old cache identity.
    mutated = HOOK_RPY + "\n# changed\n"
    mutated_hash = hashlib.sha256(mutated.encode("utf-8")).hexdigest()
    assert mutated_hash != hook_content_hash()


def test_introspect_cache_key_is_stable_and_timeout_sensitive() -> None:
    """The content key covers the hook version, options and the timeout:
    the same inputs map to one key; a different budget is a different key
    (a longer budget must be able to re-run)."""
    from converter.composite.config import load_composite_config
    from converter.composite.runtime_export import _introspect_cache_key

    cfg = load_composite_config()
    k1 = _introspect_cache_key(cfg, False, 3600.0)
    k2 = _introspect_cache_key(cfg, False, 3600.0)
    assert k1 == k2 and len(k1) == 32
    assert _introspect_cache_key(cfg, False, 2400.0) != k1
    assert _introspect_cache_key(cfg, True, 3600.0) != k1


def test_shard_integrity_gate_rejects_broken_accepts_capped() -> None:
    """Phase integrity, not coverage: a fatal or driver-crashed shard is
    rejected; a budget/cap-limited shard (meta.partial true, coverage
    flags set) is accepted — its meta TRAVELS so the summary stays honest
    (never passed off as complete coverage)."""
    import json
    import tempfile

    from converter.composite.runtime_export import _shard_phase_integrity

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "s.ndjson"
        good = [
            {"type": "meta", "partial": True, "coverage": {"carried_total_cap_exceeded": True}},
            {"type": "image_def", "name": "a", "tag": "a", "kind": "screen", "components": []},
        ]
        p.write_text("\n".join(json.dumps(r) for r in good) + "\n", encoding="utf-8")
        assert _shard_phase_integrity(p) is True

        fatal = good + [{"type": "error", "where": "fatal", "error": "boom"}]
        p.write_text("\n".join(json.dumps(r) for r in fatal) + "\n", encoding="utf-8")
        assert _shard_phase_integrity(p) is False

        driver = good + [{"type": "error", "where": "walk-driver", "error": "boom"}]
        p.write_text("\n".join(json.dumps(r) for r in driver) + "\n", encoding="utf-8")
        assert _shard_phase_integrity(p) is False

        empty = [{"type": "meta", "partial": True, "coverage": {}}]
        p.write_text("\n".join(json.dumps(r) for r in empty) + "\n", encoding="utf-8")
        assert _shard_phase_integrity(p) is False


def test_introspection_cache_hit_skips_the_engine(tmp_path: Path) -> None:
    """A phase-integrity-clean cached shard for the same content key is
    reused without launching the engine (the config's runtime executable
    does not exist, so a miss would fail fast)."""
    import json
    from dataclasses import replace

    from converter.composite.config import load_composite_config
    from converter.composite.runtime_export import (
        HOOK_VERSION,
        _introspect_cache_key,
        run_introspection,
    )

    cfg = load_composite_config()
    key = _introspect_cache_key(cfg, False, 3600.0)
    cache_dir = cfg.output_dir.parent / "composite-cache" / "introspect"
    cache_dir.mkdir(parents=True, exist_ok=True)
    shard_lines = [
        json.dumps(
            {
                "type": "meta",
                "hook_version": HOOK_VERSION,
                "partial": True,
                "coverage": {"carried_total_cap_exceeded": True},
            }
        ),
        json.dumps(
            {
                "type": "image_def",
                "name": "cachedDef",
                "tag": "cachedDef",
                "kind": "screen",
                "components": [],
                "states": [],
            }
        ),
    ]
    (cache_dir / f"introspect-{key}.ndjson").write_text(
        "\n".join(shard_lines) + "\n", encoding="utf-8"
    )
    try:
        result = run_introspection(cfg, tmp_path, timeout=3600.0)
        assert result.ok is True
        assert result.shard_path is not None
        assert result.duration_s == 0.0
        body = result.shard_path.read_text(encoding="utf-8")
        assert "cachedDef" in body
    finally:
        (cache_dir / f"introspect-{key}.ndjson").unlink(missing_ok=True)
    # A cache MISS with no engine fails fast instead of running.
    broken = replace(cfg, runtime_executable=Path("nonexistent.exe"))
    miss = run_introspection(broken, tmp_path, timeout=3600.0)
    assert miss.ok is False


def test_explicit_introspection_shard_survives_clean_and_keeps_coverage(
    tmp_path: Path,
) -> None:
    from converter.composite.generator import CompositeGenerator
    from converter.composite.runtime_export import (
        reuse_introspection_shard,
        stage_introspection_shard,
    )

    cfg = replace(
        load_composite_config(),
        output_dir=tmp_path / "game" / "composites",
        report_dir=tmp_path / "game" / "composites" / "reports",
    )
    source = cfg.report_dir / "shards" / "introspect.ndjson"
    source.parent.mkdir(parents=True)
    records = [
        {
            "type": "meta",
            "partial": True,
            "coverage": {"carried_total_cap_exceeded": True},
        },
        {
            "type": "image_def",
            "name": "preserved",
            "tag": "preserved",
            "kind": "screen",
            "components": [],
            "states": [],
        },
    ]
    source.write_text(
        "\n".join(json.dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )
    staged = stage_introspection_shard(cfg, source)
    assert staged != source
    assert staged.read_bytes() == source.read_bytes()

    CompositeGenerator(cfg)._clean_outputs()
    assert not source.exists()
    assert staged.is_file()

    result = reuse_introspection_shard(staged, cfg.report_dir / "shards")
    assert result.ok is True
    assert result.duration_s == 0.0
    assert result.meta is not None
    assert result.meta["partial"] is True
    assert result.meta["coverage"]["carried_total_cap_exceeded"] is True
    assert result.record_counts["image_def"] == 1


def test_reuse_introspection_shard_accepts_same_source_and_destination(
    tmp_path: Path,
) -> None:
    from converter.composite.runtime_export import reuse_introspection_shard

    source = tmp_path / "introspect.ndjson"
    records = [
        {"type": "meta", "partial": False},
        {
            "type": "image_def",
            "name": "demo",
            "tag": "demo",
            "kind": "simple",
            "components": [],
        },
    ]
    source.write_text(
        "\n".join(json.dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )
    result = reuse_introspection_shard(source, tmp_path)
    assert result.ok is True
    assert result.shard_path == source
    assert result.record_counts["image_def"] == 1


def test_explicit_introspection_shard_rejects_fatal_before_clean(
    tmp_path: Path,
) -> None:
    from converter.composite.runtime_export import stage_introspection_shard

    cfg = replace(
        load_composite_config(),
        output_dir=tmp_path / "game" / "composites",
        report_dir=tmp_path / "game" / "composites" / "reports",
    )
    source = cfg.report_dir / "shards" / "introspect.ndjson"
    source.parent.mkdir(parents=True)
    records = [
        {"type": "meta", "partial": True},
        {
            "type": "image_def",
            "name": "broken",
            "tag": "broken",
            "kind": "screen",
            "components": [],
        },
        {"type": "error", "where": "fatal", "error": "boom"},
    ]
    source.write_text(
        "\n".join(json.dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="phase integrity"):
        stage_introspection_shard(cfg, source)
    assert source.is_file()
