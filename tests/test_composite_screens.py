"""Interaction-preserving screen wrapper emission tests."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from converter.composite.apply.dispatch import DispatchState, state_image_name
from converter.composite.apply.rewrite import rewrite_screen_file, rewrite_screen_source
from converter.composite.apply.screens import (
    emit_screen_wrapper,
    emit_screen_wrapper_from_body,
    extract_interaction_body,
)


def _states() -> tuple[DispatchState, ...]:
    return (
        DispatchState("s0", "out/screen0.webp", {"frame": "0"}),
        DispatchState("s1", "out/screen1.webp", {"frame": "1"}),
    )


def test_dynamic_screen_wrapper_preserves_signature_scope_and_interactions() -> None:
    states = _states()
    body = """
        if photoUIActive:
            imagebutton:
                idle "gui/button.png"
                hover "gui/button-hover.png"
                action SetVariable("frame", 1)
        timer 0.1 action Return("finished")
    """
    text = emit_screen_wrapper("screen ghXS1(photoUIActive=True):", body, states)

    assert "screen ghXS1(photoUIActive=True):" in text
    assert "screen ce_ghXS1_interactions:\n" in text
    assert "screen ce_ghXS1_interactions(photoUIActive=True)" not in text
    assert "if str(frame) == '0':" in text
    assert "elif str(frame) == '1':" in text
    assert f'add "{state_image_name(states[0])}"' in text
    assert f'add "{state_image_name(states[1])}"' in text
    assert "else:\n        $ ce_unmapped_screen_" in text
    assert '        imagebutton:\n            idle "gui/button.png"' in text
    assert 'hover "gui/button-hover.png"' in text
    assert 'action SetVariable("frame", 1)' in text
    assert 'timer 0.1 action Return("finished")' in text
    assert text.index(f'add "{state_image_name(states[0])}"') < text.index(
        "use ce_ghXS1_interactions"
    )


def test_screen_wrapper_restores_negative_render_origin() -> None:
    state = DispatchState(
        "shifted", "out/shifted.webp", origin_x=-8, origin_y=-3
    )
    text = emit_screen_wrapper("screen shifted:", "    pass", (state,))
    assert 'Transform("composites/shifted.webp", xoffset=-8, yoffset=-3)' in text


def test_partial_screen_dimensions_evaluate_all_matches_without_default() -> None:
    states = (
        DispatchState("tab1", "out/tab1.webp", {"shopTab": "1"}),
        DispatchState("sub1", "out/sub1.webp", {"shopTab": "2", "shopSubTab": "1"}),
        DispatchState("sub2", "out/sub2.webp", {"shopTab": "2", "shopSubTab": "2"}),
    )
    text = emit_screen_wrapper("screen lakeShop:", "    pass", states)
    assert "ce_matches_" in text
    assert "len(ce_matches_" in text
    assert "Ambiguous composite states" in text
    assert text.index("shopSubTab") < text.index("str(shopTab) == '1'")
    assert "add ce_selected_" in text
    with pytest.raises(ValueError, match="no symbolic dispatch dimensions"):
        emit_screen_wrapper(
            "screen invalid:",
            "    pass",
            (DispatchState("default", "out/default.webp"), states[0]),
        )


def test_partial_screen_dedupes_slash_aliases_not_real_conflicts() -> None:
    first = DispatchState(
        "first",
        "out/shared.webp",
        {"shopTab": "1"},
        visual_key="raw",
    )
    slash_alias = DispatchState(
        "alias",
        "out\\shared.webp",
        {"shopTab": "1"},
        visual_key="legacy",
    )
    wrapped = emit_screen_wrapper("screen shop:", "    pass", (first, slash_alias))
    assert wrapped.count("if str(shopTab) == '1':") == 1
    assert "Ambiguous composite states" not in wrapped

    different = DispatchState(
        "different",
        "out/different.webp",
        {"shopTab": "1"},
        visual_key="different",
    )
    with pytest.raises(ValueError, match="duplicate dispatch condition"):
        emit_screen_wrapper("screen shop:", "    pass", (first, different))


def test_partial_screen_uses_only_an_explicit_runtime_base_as_fallback() -> None:
    base = DispatchState("base", "out/base.webp", grounded_base=True)
    text = emit_screen_wrapper(
        "screen gallery:",
        "    timer 0.1 action Return()",
        (base, *_states()),
    )
    assert "if len(ce_matches_" in text
    assert f'        add "{state_image_name(base)}"' in text
    assert "if str(frame) == '0':" in text
    assert "if str(frame) == '1':" in text

    with pytest.raises(ValueError, match="multiple runtime base states"):
        emit_screen_wrapper(
            "screen invalid:",
            "    pass",
            (base, DispatchState("base2", "out/base2.webp", grounded_base=True), *_states()),
        )


def test_static_screen_wrapper_supports_one_grounded_output() -> None:
    state = DispatchState("static", "out/static.webp")
    text = emit_screen_wrapper(
        "screen inventory:",
        '    key "game_menu" action ShowMenu("preferences")',
        (state,),
    )
    assert f'add "{state_image_name(state)}"' in text
    assert "init python" not in text
    assert "else:" not in text
    assert 'key "game_menu" action ShowMenu("preferences")' in text


def test_art_only_screen_does_not_require_an_interaction_stub() -> None:
    state = DispatchState("static", "out/static.webp")
    wrapped = emit_screen_wrapper_from_body(
        "screen dndXS9:",
        '    add "xxx/dnd/adv6/imp/bg.jpg"\n',
        (state,),
    )

    assert f'screen dndXS9:\n    add "{state_image_name(state)}"' in wrapped
    assert "xxx/dnd/adv6/imp/bg.jpg" not in wrapped
    assert "ce_dndXS9_interactions" not in wrapped

    # An actually empty screen is not evidence that artwork was removed.
    with pytest.raises(ValueError, match="non-empty retained body"):
        emit_screen_wrapper("screen empty:", "  \n", (state,))


def test_art_only_viewport_preserves_pan_and_zoom_properties() -> None:
    original = """
        viewport:
            xalign 0.0 yalign 0.0 xysize (1920, 1080)
            child_size (5760, 3240)
            xinitial 0.43
            yinitial 0.1
            draggable False
            mousewheel False
            arrowkeys False
            add "xxx/q1cg5/bg.jpg"
            add "xxx/q1cg5/bodyCor.png"
            if q1cg5Arms == 1:
                add "xxx/q1cg5/arms1Cor.png"
    """
    wrapped = emit_screen_wrapper_from_body(
        "screen q1cg5Cor:", original, _states()
    )

    assert "screen ce_q1cg5Cor_art:" in wrapped
    assert "screen q1cg5Cor:\n    viewport:" in wrapped
    assert "child_size (5760, 3240)" in wrapped
    assert "xinitial 0.43" in wrapped
    assert "draggable False" in wrapped
    assert "use ce_q1cg5Cor_art" in wrapped
    assert "xxx/q1cg5/" not in wrapped

    with pytest.raises(ValueError, match="inside a layout or interaction"):
        emit_screen_wrapper_from_body(
            "screen unsafe:",
            'viewport:\n    add "old.png"\n    imagebutton:\n        idle "button.png"\n',
            _states(),
        )


def test_art_viewport_retains_only_real_conflict_conditions_natively() -> None:
    original = """
        viewport:
            child_size (5760, 3240)
            draggable False
            add "xxx/q1cg5/bg.jpg"
            add "xxx/q1cg5/bodyCor.png"
    """
    conflict_a = DispatchState(
        "conflict-a", "out/a.webp", {"frame": "0"}, visual_key="a"
    )
    conflict_b = DispatchState(
        "conflict-b", "out/b.webp", {"frame": "0"}, visual_key="b"
    )
    good = DispatchState("good", "out/good.webp", {"frame": "1"})
    wrapped = emit_screen_wrapper_from_body(
        "screen q1cg5Cor:", original, (conflict_a, conflict_b, good)
    )

    assert "if str(frame) == '0':\n        viewport:" in wrapped
    assert "xxx/q1cg5/bg.jpg" in wrapped
    assert "if str(frame) == '1':" in wrapped
    assert state_image_name(good) in wrapped
    assert state_image_name(conflict_a) not in wrapped
    assert state_image_name(conflict_b) not in wrapped
    assert wrapped.count("xxx/q1cg5/bg.jpg") == 1


def test_screen_wrapper_rejects_default_fallbacks_and_leftover_adds() -> None:
    with pytest.raises(ValueError, match="catch-all default is forbidden"):
        emit_screen_wrapper(
            "screen dynamic:",
            "    pass",
            (
                DispatchState("s0", "out/a.webp"),
                DispatchState("s1", "out/b.webp"),
            ),
        )
    with pytest.raises(ValueError, match="contains a baked add"):
        emit_screen_wrapper(
            "screen unsafe:",
            '    fixed:\n        add "old.png"\n        text "keep"',
            _states(),
        )


def test_interaction_extraction_preserves_conditional_flow_and_controls() -> None:
    original = """
        add "xxx/bg.jpg"
        if head == 1:
            add "xxx/head1.png"
        elif head == 2:
            add "xxx/head2.png"
            text "Head 2"
        else:
            add "xxx/default.png"
        if photoUIActive:
            hbox:
                imagebutton:
                    idle "gui/button.png"
                    action SetVariable("head", 1)
    """
    extracted = extract_interaction_body(original)
    assert extracted.removed_adds == 4
    assert 'add "xxx/' not in extracted.source
    assert extracted.source.count("pass") == 2
    assert 'text "Head 2"' in extracted.source
    assert 'action SetVariable("head", 1)' in extracted.source

    states = (
        DispatchState("h1", "out/head1.webp", {"head": "1"}),
        DispatchState("h2", "out/head2.webp", {"head": "2"}),
    )
    wrapped = emit_screen_wrapper_from_body("screen ghXS1:", original, states)
    assert "xxx/bg.jpg" not in wrapped
    assert "xxx/head1.png" not in wrapped
    assert 'add "ce_state_' in wrapped
    assert 'action SetVariable("head", 1)' in wrapped


def test_interaction_extraction_rejects_mixed_layout_and_nested_add() -> None:
    with pytest.raises(ValueError, match="inside a layout or interaction"):
        extract_interaction_body(
            'vbox:\n    add "old.png"\n    text "keep"'
        )
    with pytest.raises(ValueError, match="inside a layout or interaction"):
        extract_interaction_body(
            'vbox:\n    if visible:\n        add "old.png"'
        )


def test_interaction_extraction_removes_add_property_blocks() -> None:
    extracted = extract_interaction_body(
        'add "old.png":\n    xalign 0.5\n    yalign 0.5\ntext "retained"'
    )
    assert extracted.removed_adds == 1
    assert "old.png" not in extracted.source
    assert "xalign" not in extracted.source
    assert 'text "retained"' in extracted.source


def test_screen_source_rewrite_is_idempotent_and_keeps_call_sites(tmp_path: Path) -> None:
    original = (
        "screen ghXS1:\n"
        '    add "old/background.png"\n'
        "    imagebutton:\n"
        '        idle "gui/button.png"\n'
        '        action SetVariable("frame", 1)\n'
        "\n"
        "label start:\n"
        "    call screen ghXS1\n"
    )
    result = rewrite_screen_source(
        original,
        source_file="game/xxx.rpy",
        screen_name="ghXS1",
        states=_states(),
    )
    assert result.blocked == ()
    assert len(result.edits) == 1
    assert "old/background.png" not in result.source
    assert "    call screen ghXS1\n" in result.source
    assert "screen ce_ghXS1_interactions:" in result.source
    assert 'action SetVariable("frame", 1)' in result.source

    second = rewrite_screen_source(
        result.source,
        source_file="game/xxx.rpy",
        screen_name="ghXS1",
        states=_states(),
    )
    assert second.edits == ()
    assert second.blocked == ()
    assert second.source == result.source
    assert second.source_hash_after == result.source_hash_after

    path = tmp_path / "xxx.rpy"
    path.write_text(original, encoding="utf-8")
    written = rewrite_screen_file(path, screen_name="ghXS1", states=_states(), write=True)
    assert path.read_text(encoding="utf-8") == written.source
    assert path.with_name("xxx.rpy.bak").read_text(encoding="utf-8") == original
    assert not path.with_name("xxx.rpy.tmp").exists()


def test_screen_source_rewrite_blocks_unsafe_layout_without_changes() -> None:
    original = (
        "screen unsafe:\n"
        "    vbox:\n"
        '        add "old.png"\n'
        '        text "keep"\n'
    )
    result = rewrite_screen_source(
        original,
        source_file="game/unsafe.rpy",
        screen_name="unsafe",
        states=_states(),
    )
    assert result.source == original
    assert result.edits == ()
    assert "inside a layout or interaction" in result.blocked[0]


def test_screen_wrapper_requires_valid_header_and_retained_body() -> None:
    with pytest.raises(ValueError, match="invalid screen header"):
        emit_screen_wrapper("screen bad-name:", "    pass", _states())
    with pytest.raises(ValueError, match="non-empty retained body"):
        emit_screen_wrapper("screen empty:", "  \n", _states())


def test_nested_drag_child_uses_exact_states_with_native_fallback() -> None:
    nested = (
        DispatchState("idle", "out/idle.webp", {"active": "False"}),
        DispatchState("hover", "out/hover.webp", {"active": "True"}),
    )
    text = emit_screen_wrapper_from_body(
        "screen alchemy:",
        """
        add "old/background.png"
        draggroup:
            drag:
                child "itemGraphic"
                draggable True
                hovered SetVariable("active", True)
                unhovered SetVariable("active", False)
        """,
        (DispatchState("background", "out/background.webp"),),
        nested_states={"itemGraphic": nested},
    )

    assert "child DynamicDisplayable(ce_nested_" in text
    assert "ce_values={'active': active}" in text
    assert "str(ce_values.get('active')) == 'False'" in text
    assert "str(ce_values.get('active')) == 'True'" in text
    assert "return 'itemGraphic', None" in text
    assert f"return {state_image_name(nested[0])!r}, None" in text
    assert f"return {state_image_name(nested[1])!r}, None" in text
    assert 'child "itemGraphic"' not in text
    assert "draggable True" in text
    assert 'hovered SetVariable("active", True)' in text


def test_nested_conflicting_execution_conditions_stay_native() -> None:
    nested = (
        DispatchState("first", "out/first.webp", {"active": "False"}),
        DispatchState("second", "out/second.webp", {"active": "False"}),
    )
    text = emit_screen_wrapper_from_body(
        "screen sample:",
        'add "old.png"\ndrag:\n    child "itemGraphic"\n',
        (DispatchState("background", "out/background.webp"),),
        nested_states={"itemGraphic": nested},
    )
    assert 'child "itemGraphic"' in text
    assert "ce_nested_" not in text


def test_interaction_only_states_emit_no_static_image_or_placeholder() -> None:
    empty = DispatchState("empty", "", {"frame": "0"}, empty=True)
    full = DispatchState("full", "out/full.webp", {"frame": "1"})
    text = emit_screen_wrapper(
        "screen controls:",
        "    timer 0.1 action Return()",
        (empty, full),
    )

    assert "if str(frame) == '0':\n        pass" in text
    assert f"elif str(frame) == '1':\n        add \"{state_image_name(full)}\"" in text
    assert text.count("image ce_state_") == 1
    assert state_image_name(empty) not in text

    only_empty = emit_screen_wrapper(
        "screen controls:",
        "    timer 0.1 action Return()",
        (DispatchState("empty", "", empty=True),),
    )
    assert "    add " not in only_empty
    assert "image ce_state_" not in only_empty
    assert "screen ce_controls_interactions:" in only_empty


@pytest.mark.skipif(
    os.environ.get("RUN_ENGINE_SMOKE") != "1",
    reason="engine-backed screen compilation; set RUN_ENGINE_SMOKE=1 to run",
)
def test_generated_screen_compiles_with_real_renpy(tmp_path: Path) -> None:
    from converter.composite.apply.verify import compile_renpy_project
    from converter.composite.config import load_composite_config

    config = load_composite_config()
    assert config.runtime_executable is not None
    game = tmp_path / "game"
    game.mkdir()
    generated = emit_screen_wrapper_from_body(
        "screen ghXS1:",
        'add "old.png"\n'
        "imagebutton:\n"
        '    idle "gui/button.png"\n'
        '    action SetVariable("frame", 1)\n',
        _states(),
    )
    (game / "screen_test.rpy").write_text(
        generated + "\nlabel start:\n    call screen ghXS1\n",
        encoding="utf-8",
    )
    result = compile_renpy_project(
        tmp_path,
        runtime_python=config.runtime_executable,
        launcher=config.runtime_base / config.launcher_name,
        runtime_base=config.runtime_base,
    )
    assert result.returncode == 0, result.output


@pytest.mark.skipif(
    os.environ.get("RUN_ENGINE_SMOKE") != "1",
    reason="engine-backed art viewport compilation; set RUN_ENGINE_SMOKE=1 to run",
)
def test_art_viewport_conflict_wrapper_compiles_with_real_renpy(tmp_path: Path) -> None:
    from PIL import Image

    from converter.composite.apply.verify import compile_renpy_project
    from converter.composite.config import load_composite_config

    config = load_composite_config()
    assert config.runtime_executable is not None
    game = tmp_path / "game"
    composites = game / "composites"
    composites.mkdir(parents=True)
    Image.new("RGBA", (2, 2), (20, 40, 60, 255)).save(game / "old.png")
    Image.new("RGBA", (2, 2), (20, 40, 60, 255)).save(composites / "good.png")
    original = """
        viewport:
            child_size (5760, 3240)
            draggable False
            add "old.png"
    """
    states = (
        DispatchState("conflict-a", "out/a.webp", {"frame": "0"}, visual_key="a"),
        DispatchState("conflict-b", "out/b.webp", {"frame": "0"}, visual_key="b"),
        DispatchState("good", str(composites / "good.png"), {"frame": "1"}),
    )
    generated = emit_screen_wrapper_from_body(
        "screen q1cg5Cor:", original, states, game_folder=game
    )
    (game / "screen_test.rpy").write_text(
        generated + "\nlabel start:\n    call screen q1cg5Cor\n",
        encoding="utf-8",
    )
    result = compile_renpy_project(
        tmp_path,
        runtime_python=config.runtime_executable,
        launcher=config.runtime_base / config.launcher_name,
        runtime_base=config.runtime_base,
    )
    assert result.returncode == 0, result.output


@pytest.mark.skipif(
    os.environ.get("RUN_ENGINE_SMOKE") != "1",
    reason="engine-backed nested child dispatch; set RUN_ENGINE_SMOKE=1 to run",
)
def test_nested_child_dispatch_executes_with_native_fallback(tmp_path: Path) -> None:
    import subprocess

    from converter.composite.config import load_composite_config
    from converter.composite.storage.db import stable_hash

    config = load_composite_config()
    assert config.runtime_executable is not None
    game = tmp_path / "game"
    composites = game / "composites"
    composites.mkdir(parents=True)
    from PIL import Image

    nested: list[DispatchState] = []
    for state_id, active in (("idle", "False"), ("hover", "True")):
        output = composites / f"{state_id}.png"
        Image.new("RGBA", (4, 4), (20, 40, 60, 255)).save(output)
        nested.append(DispatchState(state_id, str(output), {"active": active}))
    generated = emit_screen_wrapper_from_body(
        "screen alchemy:",
        'add "old.png"\ndrag:\n    child "itemGraphic"\n    draggable True\n',
        (DispatchState("background", str(composites / "idle.png")),),
        game_folder=game,
        nested_states={"itemGraphic": tuple(nested)},
    )
    function_name = "ce_nested_" + stable_hash(
        {"screen": "alchemy", "child": "itemGraphic"}
    )[:16]
    marker = tmp_path / "nested-ok.txt"
    (game / "nested_test.rpy").write_text(
        generated
        + f"""
default active = False
label start:
    $ assert {function_name}(0, 0, {{'active': 'False'}})[0] == {state_image_name(nested[0])!r}
    $ assert {function_name}(0, 0, {{'active': 'True'}})[0] == {state_image_name(nested[1])!r}
    $ assert {function_name}(0, 0, {{'active': 'unobserved'}})[0] == 'itemGraphic'
    $ open({str(marker)!r}, "w", encoding="utf-8").write("ok")
    $ renpy.quit()
""",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update(
        {
            "SDL_AUDIODRIVER": "dummy",
            "RENPY_LESS_UPDATES": "1",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    result = subprocess.run(
        [
            str(config.runtime_executable),
            str(config.runtime_base / config.launcher_name),
            str(tmp_path),
            "run",
            "--savedir",
            str(tmp_path / "saves"),
        ],
        cwd=config.runtime_base,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.output
    assert marker.read_text(encoding="utf-8") == "ok", result.output


@pytest.mark.skipif(
    os.environ.get("RUN_ENGINE_SMOKE") != "1",
    reason="engine-backed partial screen dispatch; set RUN_ENGINE_SMOKE=1 to run",
)
def test_partial_screen_dimensions_select_exact_background(tmp_path: Path) -> None:
    import subprocess

    from converter.composite.config import load_composite_config
    from converter.composite.storage.db import stable_hash

    config = load_composite_config()
    assert config.runtime_executable is not None
    game = tmp_path / "game"
    composites = game / "composites"
    composites.mkdir(parents=True)
    from PIL import Image

    states: list[DispatchState] = []
    for state_id, overrides in (
        ("tab1", {"shopTab": "1"}),
        ("sub1", {"shopTab": "2", "shopSubTab": "1"}),
        ("sub2", {"shopTab": "2", "shopSubTab": "2"}),
    ):
        output = composites / f"{state_id}.png"
        Image.new("RGBA", (4, 4), (20, 40, 60, 255)).save(output)
        states.append(DispatchState(state_id, str(output), overrides))
    selected_name = "ce_selected_" + stable_hash({"screen": "lakeShop"})[:16]
    body = (
        f'on "show" action SetVariable("selected_bg", {selected_name})\n'
        'timer 0.05 action Return("done")'
    )
    (game / "shop.rpy").write_text(
        emit_screen_wrapper("screen lakeShop:", body, tuple(states), game_folder=game),
        encoding="utf-8",
    )
    marker = tmp_path / "partial-ok.txt"
    (game / "partial_test.rpy").write_text(
        f"""
default shopTab = 2
default shopSubTab = 1
default selected_bg = ""
label start:
    $ renpy.call_screen("lakeShop")
    $ assert selected_bg == {state_image_name(states[1])!r}
    $ open({str(marker)!r}, "w", encoding="utf-8").write(selected_bg)
    $ renpy.quit()
""",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update(
        {
            "SDL_AUDIODRIVER": "dummy",
            "RENPY_LESS_UPDATES": "1",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    result = subprocess.run(
        [
            str(config.runtime_executable),
            str(config.runtime_base / config.launcher_name),
            str(tmp_path),
            "run",
            "--savedir",
            str(tmp_path / "saves"),
        ],
        cwd=config.runtime_base,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.output
    assert marker.read_text(encoding="utf-8") == state_image_name(states[1]), result.output


@pytest.mark.skipif(
    os.environ.get("RUN_ENGINE_SMOKE") != "1",
    reason="engine-backed screen interaction; set RUN_ENGINE_SMOKE=1 to run",
)
def test_screen_wrapper_preserves_sdl_click_hover_timer_and_return(tmp_path: Path) -> None:
    import subprocess

    from converter.composite.config import load_composite_config

    config = load_composite_config()
    assert config.runtime_executable is not None
    game = tmp_path / "game"
    composites = game / "composites"
    composites.mkdir(parents=True)
    from PIL import Image

    output = composites / "background.png"
    Image.new("RGBA", (4, 4), (20, 40, 60, 255)).save(output)
    state = DispatchState("background", str(output))
    button_body = """
        add "old.png"
        imagebutton:
            idle "gui/idle.png"
            hover "gui/hover.png"
            hovered SetVariable("hovered", True)
            action Return("clicked")
        timer 2.0 action Return("wrong-timer")
    """
    timer_body = """
        add "old.png"
        timer 0.05 action Return("timer")
    """
    (game / "screens.rpy").write_text(
        emit_screen_wrapper_from_body("screen ghXS1:", button_body, (state,), game_folder=game)
        + "\n"
        + emit_screen_wrapper_from_body("screen timerScreen:", timer_body, (state,), game_folder=game),
        encoding="utf-8",
    )
    gui = game / "gui"
    gui.mkdir()
    for name in ("idle.png", "hover.png"):
        Image.new("RGBA", (100, 100), (255, 255, 255, 255)).save(gui / name)
    marker = tmp_path / "interaction-ok.txt"
    (game / "interaction_test.rpy").write_text(
        f"""
default hovered = False
init python:
    ce_driver_ticks = 0
    ce_driver_pressed = False
    def ce_drive_interaction():
        global ce_driver_ticks, ce_driver_pressed
        ce_driver_ticks += 1
        import renpy.test.testmouse as testmouse
        surface = pygame_sdl2.display.get_surface()
        if surface is None:
            return
        width, height = surface.get_size()
        x = int(50 * width / renpy.config.screen_width)
        y = int(50 * height / renpy.config.screen_height)
        if ce_driver_ticks == 5:
            testmouse.move_mouse(x, y)
        elif ce_driver_ticks == 8 and not ce_driver_pressed:
            testmouse.press_mouse(1)
            ce_driver_pressed = True
        elif ce_driver_ticks == 10 and ce_driver_pressed:
            testmouse.release_mouse(1)
    config.periodic_callbacks.append(ce_drive_interaction)
label start:
    $ clicked = renpy.call_screen("ghXS1")
    $ timed = renpy.call_screen("timerScreen")
    $ assert clicked == "clicked"
    $ assert timed == "timer"
    $ assert hovered
    $ open({str(marker)!r}, "w", encoding="utf-8").write(clicked + ":" + timed)
    $ renpy.quit()
""",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env.update(
        {
            "SDL_AUDIODRIVER": "dummy",
            "RENPY_LESS_UPDATES": "1",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    result = subprocess.run(
        [
            str(config.runtime_executable),
            str(config.runtime_base / config.launcher_name),
            str(tmp_path),
            "run",
            "--savedir",
            str(tmp_path / "saves"),
        ],
        cwd=config.runtime_base,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.output
    assert marker.read_text(encoding="utf-8") == "clicked:timer", result.output
