"""Static image-attribute dispatch tests."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from converter.composite.apply.attributes import (
    emit_attribute_dispatch,
    emit_static_attribute_dispatch,
)
from converter.composite.apply.dispatch import DispatchState, state_image_name


def test_static_attribute_dispatch_canonicalizes_and_guards_originals(tmp_path: Path) -> None:
    states = (
        DispatchState("base", "out/base.webp"),
        DispatchState("body", "out/body.webp", attributes=("yb1",)),
        DispatchState("combo", "out/combo.webp", attributes=("ye3", "yb1", "yb1")),
    )
    text = emit_static_attribute_dispatch("you", states, game_folder=tmp_path)

    assert "init 900 python:" in text
    assert "init 1000:" in text
    assert "init 1001 python:" in text
    assert "init 1002 python:" in text
    assert f'image you = "{state_image_name(states[0])}"' in text
    assert f'image you yb1 = "{state_image_name(states[1])}"' in text
    assert f'image you yb1 ye3 = "{state_image_name(states[2])}"' in text
    assert "_choose_attributes" in text
    assert "renpy.config.adjust_attributes['you']" in text
    assert "_ce_unmapped" in text


def test_combined_attribute_dispatch_maps_each_exact_state() -> None:
    states = (
        DispatchState("body0", "out/body0.webp", {"outfit": "0"}, attributes=("yb1",)),
        DispatchState("body1", "out/body1.webp", {"outfit": "1"}, attributes=("yb1",)),
        DispatchState(
            "combo1",
            "out/combo1.webp",
            {"expression": "1"},
            attributes=("yb1", "ye3"),
        ),
    )
    text = emit_attribute_dispatch("you", states)
    assert "image you yb1 = DynamicDisplayable(" in text
    assert "image you yb1 ye3 = DynamicDisplayable(" in text
    assert "str(getattr(renpy.store, 'outfit')) == '0'" in text
    assert "str(getattr(renpy.store, 'outfit')) == '1'" in text
    assert "str(getattr(renpy.store, 'expression')) == '1'" in text
    assert f'return "{state_image_name(states[0])}", None' in text
    assert f'return "{state_image_name(states[2])}", None' in text
    assert "Unmapped composite state for you" in text

    with pytest.raises(ValueError, match="inconsistent symbolic dimensions"):
        emit_attribute_dispatch(
            "you",
            (
                states[0],
                DispatchState("static-body", "out/static.webp", attributes=("yb1",)),
            ),
        )


def test_attribute_dispatch_retains_only_conflicting_groups_natively() -> None:
    conflict_a = DispatchState(
        "conflict-a",
        "out/conflict-a.webp",
        {"outfit": "1"},
        attributes=("yb1",),
    )
    conflict_b = DispatchState(
        "conflict-b",
        "out/conflict-b.webp",
        {"outfit": "1"},
        attributes=("yb1",),
    )
    good = DispatchState(
        "good",
        "out/good.webp",
        {"outfit": "1"},
        attributes=("ye3",),
    )
    text = emit_attribute_dispatch(
        "you",
        (conflict_a, conflict_b, good),
        allow_native_conflicts=True,
    )

    assert "image you ye3 = DynamicDisplayable(" in text
    assert "image you yb1 = DynamicDisplayable(" not in text
    assert "ce_native_attrs_" in text
    assert "('yb1',)" in text
    assert "if ce_canonical_" in text
    assert state_image_name(conflict_a) not in text
    assert state_image_name(conflict_b) not in text
    assert state_image_name(good) in text

    with pytest.raises(ValueError, match="duplicate attribute dispatch state"):
        emit_attribute_dispatch("you", (conflict_a, conflict_b, good))


def test_attribute_dispatch_restores_negative_render_origin() -> None:
    state = DispatchState(
        "shifted",
        "out/shifted.webp",
        {"outfit": "1"},
        attributes=("yb1",),
        origin_x=-4,
        origin_y=-6,
    )
    text = emit_attribute_dispatch("you", (state,))
    assert 'Transform("composites/shifted.webp", xoffset=-4, yoffset=-6)' in text


def test_static_attribute_dispatch_rejects_duplicate_and_combined_states() -> None:
    with pytest.raises(ValueError, match="duplicate static attribute state"):
        emit_static_attribute_dispatch(
            "you",
            (
                DispatchState("s1", "out/a.webp", attributes=("yb1", "ye3")),
                DispatchState("s2", "out/b.webp", attributes=("ye3", "yb1")),
            ),
        )
    with pytest.raises(ValueError, match="combined attributes and symbolic dimensions"):
        emit_static_attribute_dispatch(
            "you",
            (DispatchState("s1", "out/a.webp", {"outfit": "1"}, attributes=("yb1",)),),
        )


@pytest.mark.skipif(
    os.environ.get("RUN_ENGINE_SMOKE") != "1",
    reason="engine-backed attribute dispatch; set RUN_ENGINE_SMOKE=1 to run",
)
def test_static_attribute_dispatch_selects_and_rejects_in_real_renpy(tmp_path: Path) -> None:
    from converter.composite.config import load_composite_config

    config = load_composite_config()
    assert config.runtime_executable is not None
    game = tmp_path / "game"
    composites = game / "composites"
    composites.mkdir(parents=True)
    states: list[DispatchState] = []
    for state_id, attributes in (
        ("base", ()),
        ("body", ("yb1",)),
        ("combo", ("ye3", "yb1", "yb1")),
    ):
        output = composites / f"{state_id}.png"
        Image.new("RGBA", (2, 2), (20, 40, 60, 255)).save(output)
        states.append(DispatchState(state_id, str(output), attributes=attributes))
    generated = emit_static_attribute_dispatch("you", tuple(states), game_folder=game)
    original = """
layeredimage you:
    group body:
        attribute yb1:
            Solid("#110000")
        attribute yb2:
            Solid("#220000")
    group eyes:
        attribute ye3:
            Solid("#001100")
        attribute ye4:
            Solid("#002200")
"""
    marker = tmp_path / "attribute-ok.txt"
    script = (
        original
        + generated
        + f"""
label start:
    $ renpy.show("you yb1")
    $ selected = renpy.game.context().images.apply_attributes("master", "you", ("you", "yb1"))
    $ assert selected == ("you", "yb1")
    $ assert renpy.display.image.images[selected]._ce_composite_attributes == ("yb1",)
    $ renpy.show("you ye3")
    $ selected = renpy.game.context().images.apply_attributes("master", "you", ("you", "ye3"))
    $ assert selected == ("you", "yb1", "ye3")
    $ assert renpy.display.image.images[selected]._ce_composite_attributes == ("yb1", "ye3")
    python:
        for attribute_name in ("you yb2", "you never"):
            try:
                renpy.show(attribute_name)
            except Exception as exc:
                assert "Unmapped composite attributes" in str(exc)
            else:
                raise Exception("unknown attributes did not fail: " + attribute_name)
        with open({str(marker)!r}, "w", encoding="utf-8") as marker_file:
            marker_file.write("ok")
    $ renpy.quit()
"""
    )
    (game / "attribute_test.rpy").write_text(script, encoding="utf-8")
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
    reason="engine-backed native attribute-group fallback; set RUN_ENGINE_SMOKE=1 to run",
)
def test_conflicting_attribute_group_uses_original_in_real_renpy(tmp_path: Path) -> None:
    from converter.composite.config import load_composite_config

    config = load_composite_config()
    assert config.runtime_executable is not None
    game = tmp_path / "game"
    composites = game / "composites"
    composites.mkdir(parents=True)
    conflict_a = DispatchState(
        "conflict-a",
        "out/conflict-a.webp",
        {"outfit": "1"},
        attributes=("yb1",),
    )
    conflict_b = DispatchState(
        "conflict-b",
        "out/conflict-b.webp",
        {"outfit": "1"},
        attributes=("yb1",),
    )
    combo_path = composites / "combo.png"
    Image.new("RGBA", (2, 2), (20, 40, 60, 255)).save(combo_path)
    combo = DispatchState(
        "combo",
        str(combo_path),
        {"outfit": "1"},
        attributes=("yb1", "ye3"),
    )
    generated = emit_attribute_dispatch(
        "you",
        (conflict_a, conflict_b, combo),
        game_folder=game,
        allow_native_conflicts=True,
    )
    original = """
default outfit = 0
layeredimage you:
    group body:
        attribute yb1:
            Solid("#110000")
        attribute yb2:
            Solid("#220000")
    group eyes:
        attribute ye3:
            Solid("#001100")
        attribute ye4:
            Solid("#002200")
"""
    marker = tmp_path / "native-attribute-group-ok.txt"
    (game / "native_attribute_test.rpy").write_text(
        original
        + generated
        + f"""
label start:
    $ outfit = 1
    $ renpy.show("you yb1")
    $ selected = renpy.game.context().images.apply_attributes("master", "you", ("you", "yb1"))
    $ assert selected == ("you", "yb1")
    $ native_target = renpy.display.image.ImageReference(selected).find_target()
    $ assert native_target is not None
    $ assert getattr(native_target, "_ce_composite_attributes", None) is None
    $ renpy.show("you ye3")
    $ selected = renpy.game.context().images.apply_attributes("master", "you", ("you", "ye3"))
    $ assert selected == ("you", "yb1", "ye3")
    $ assert renpy.display.image.images[selected].function(0, 0)[0] == {state_image_name(combo)!r}
    python:
        try:
            renpy.show("you yb2")
        except Exception as exc:
            assert "Unmapped composite attributes" in str(exc)
        else:
            raise Exception("unknown attribute group did not fail")
        with open({str(marker)!r}, "w", encoding="utf-8") as marker_file:
            marker_file.write("ok")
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
    reason="engine-backed combined dispatch; set RUN_ENGINE_SMOKE=1 to run",
)
def test_combined_attribute_and_variable_dispatch_in_real_renpy(tmp_path: Path) -> None:
    from converter.composite.config import load_composite_config

    config = load_composite_config()
    assert config.runtime_executable is not None
    game = tmp_path / "game"
    composites = game / "composites"
    composites.mkdir(parents=True)
    states: list[DispatchState] = []
    for state_id, outfit, attributes in (
        ("body0", "0", ("yb1",)),
        ("body1", "1", ("yb1",)),
        ("combo1", "1", ("yb1", "ye3")),
    ):
        output = composites / f"{state_id}.png"
        Image.new("RGBA", (2, 2), (20, 40, 60, 255)).save(output)
        states.append(
            DispatchState(state_id, str(output), {"outfit": outfit}, attributes=attributes)
        )
    generated = emit_attribute_dispatch("you", tuple(states), game_folder=game)
    original = """
default outfit = 0
define y = Character("You", image="you")
layeredimage you:
    group body:
        attribute yb1:
            Solid("#110000")
        attribute yb2:
            Solid("#220000")
    group eyes:
        attribute ye3:
            Solid("#001100")
        attribute ye4:
            Solid("#002200")
"""
    marker = tmp_path / "combined-ok.txt"
    script = (
        original
        + generated
        + f"""
label start:
    $ renpy.show("you yb1")
    $ selected = renpy.game.context().images.apply_attributes("master", "you", ("you", "yb1"))
    $ assert renpy.display.image.images[selected].function(0, 0)[0] == {state_image_name(states[0])!r}
    $ outfit = 1
    $ renpy.show("you yb1")
    $ selected = renpy.game.context().images.apply_attributes("master", "you", ("you", "yb1"))
    $ assert renpy.display.image.images[selected].function(0, 0)[0] == {state_image_name(states[1])!r}
    y ye3 "hello" nointeract
    $ assert _last_say_what == "hello"
    $ selected = renpy.game.context().images.apply_attributes("master", "you", ("you", "ye3"))
    $ assert selected == ("you", "yb1", "ye3")
    $ assert renpy.display.image.images[selected].function(0, 0)[0] == {state_image_name(states[2])!r}
    $ outfit = 0
    $ selected = renpy.game.context().images.apply_attributes("master", "you", ("you",))
    python:
        try:
            renpy.display.image.images[selected].function(0, 0)
        except Exception as exc:
            assert "Unmapped composite state" in str(exc)
        else:
            raise Exception("unknown attribute/variable combination did not fail")
        with open({str(marker)!r}, "w", encoding="utf-8") as marker_file:
            marker_file.write("ok")
    $ renpy.quit()
"""
    )
    (game / "combined_test.rpy").write_text(script, encoding="utf-8")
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
