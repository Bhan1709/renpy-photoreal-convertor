"""Tests for expression operand patching in the apply pass."""

from __future__ import annotations

from pathlib import Path

from converter.compose.apply_pass.script_patch import (
    adoption_keys_for_manifest,
    apply_expression_patches,
    plan_expression_patches,
)
from converter.compose.recipes.adoption import adoption_key_for

_KEY = adoption_key_for("xxx/alien/alien3Eye.png")


def _keys(*paths: str) -> dict[str, str]:
    return {path: adoption_key_for(path) for path in paths}


def test_patched_line_simple() -> None:
    from converter.compose.apply_pass.script_patch import _patched_line

    result = _patched_line(
        '    show expression "xxx/alien/alien3Eye.png"\n',
        _KEY,
    )
    assert result == f"    show {_KEY}\n"


def test_patched_line_hide() -> None:
    from converter.compose.apply_pass.script_patch import _patched_line

    result = _patched_line(
        '    hide expression "xxx/alien/alien3Eye.png" with d5\n',
        _KEY,
    )
    assert result == f"    hide {_KEY} with d5\n"


def test_patched_line_with_colon() -> None:
    from converter.compose.apply_pass.script_patch import _patched_line

    result = _patched_line(
        '        show expression "gui/stump.png":\n',
        adoption_key_for("gui/stump.png"),
    )
    assert result == f"        show {adoption_key_for('gui/stump.png')}:\n"


def test_patched_line_with_at_clause() -> None:
    from converter.compose.apply_pass.script_patch import _patched_line

    result = _patched_line(
        '    show expression "chars/player/armL/whiskey.png" at le\n',
        adoption_key_for("chars/player/armL/whiskey.png"),
    )
    assert result == (
        f"    show {adoption_key_for('chars/player/armL/whiskey.png')} at le\n"
    )


def test_patched_line_bare_expression_returns_none() -> None:
    from converter.compose.apply_pass.script_patch import _patched_line

    assert _patched_line("    show expression youarebeing:\n", _KEY) is None


def test_patched_line_already_patched_returns_none() -> None:
    from converter.compose.apply_pass.script_patch import _patched_line

    assert _patched_line(f"    show {_KEY}\n", _KEY) is None


def test_plan_expression_patches_empty() -> None:
    targets, expected, ids = plan_expression_patches([], {}, Path("."))
    assert targets == {}
    assert expected == {}
    assert ids == ()


def test_plan_expression_patches_missing_script(tmp_path: Path) -> None:
    targets, expected, ids = plan_expression_patches(
        ["missing.rpy"], _keys("xxx/alien/alien3Eye.png"), tmp_path
    )
    assert targets == {}
    assert expected == {}
    assert ids == ()


def test_plan_expression_patches_matching_line(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_bytes(b'    show expression "xxx/alien/alien3Eye.png"\n')

    targets, expected, ids = plan_expression_patches(
        ["camp.rpy"], _keys("xxx/alien/alien3Eye.png"), tmp_path
    )

    assert script in targets
    assert targets[script] == f"    show {_KEY}\n".encode()
    assert expected[script] == b'    show expression "xxx/alien/alien3Eye.png"\n'
    assert ids == ("camp.rpy:1",)


def test_plan_expression_patches_patches_hide(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_bytes(b'    hide expression "xxx/alien/alien3Eye.png" with d5\n')

    targets, _expected, ids = plan_expression_patches(
        ["camp.rpy"], _keys("xxx/alien/alien3Eye.png"), tmp_path
    )

    assert targets[script] == f"    hide {_KEY} with d5\n".encode()
    assert ids == ("camp.rpy:1",)


def test_plan_expression_patches_unmatched_path(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_bytes(b'    show expression "not/published.png"\n')

    targets, expected, ids = plan_expression_patches(
        ["camp.rpy"], _keys("xxx/alien/alien3Eye.png"), tmp_path
    )

    assert targets == {}
    assert expected == {}
    assert ids == ()
    assert script.read_bytes() == b'    show expression "not/published.png"\n'


def test_plan_expression_patches_idempotent(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    original = f"    show {_KEY}\n".encode()
    script.write_bytes(original)

    targets, expected, ids = plan_expression_patches(
        ["camp.rpy"], _keys("xxx/alien/alien3Eye.png"), tmp_path
    )

    assert targets == {}
    assert expected == {}
    assert ids == ()
    assert script.read_bytes() == original


def test_plan_expression_patches_multiple_scripts(tmp_path: Path) -> None:
    script_a = tmp_path / "camp.rpy"
    script_a.write_bytes(
        b'    show expression "xxx/alien/alien3Eye.png"\n'
        b'    show expression "gui/stump.png":\n',
    )
    script_b = tmp_path / "work.rpy"
    script_b.write_bytes(b'        show expression "gui/mining/bg.jpg"\n')

    keys = _keys(
        "xxx/alien/alien3Eye.png",
        "gui/stump.png",
        "gui/mining/bg.jpg",
    )
    targets, _expected, ids = plan_expression_patches(
        ["camp.rpy", "work.rpy"], keys, tmp_path
    )

    assert len(targets) == 2
    assert targets[script_a] == (
        f"    show {keys['xxx/alien/alien3Eye.png']}\n"
        f"    show {keys['gui/stump.png']}:\n"
    ).encode()
    assert targets[script_b] == (
        f"        show {keys['gui/mining/bg.jpg']}\n"
    ).encode()
    assert sorted(ids) == ["camp.rpy:1", "camp.rpy:2", "work.rpy:1"]


def test_plan_expression_patches_preserves_crlf(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_bytes(b'    show expression "xxx/alien/alien3Eye.png"\r\n')

    targets, _expected, _ids = plan_expression_patches(
        ["camp.rpy"], _keys("xxx/alien/alien3Eye.png"), tmp_path
    )

    assert targets[script] == f"    show {_KEY}\r\n".encode()


def test_plan_expression_patches_ignores_non_utf8(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_bytes(b'    show expression "\xff\xfe.png"\n')

    targets, _expected, _ids = plan_expression_patches(
        ["camp.rpy"], _keys("xxx/alien/alien3Eye.png"), tmp_path
    )

    assert targets == {}


def test_apply_expression_patches_writes_files(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_bytes(b'    show expression "xxx/alien/alien3Eye.png"\n')

    ids = apply_expression_patches(
        ["camp.rpy"], _keys("xxx/alien/alien3Eye.png"), tmp_path
    )

    assert ids == ("camp.rpy:1",)
    assert script.read_text(encoding="utf-8") == f"    show {_KEY}\n"


def test_apply_expression_patches_idempotent(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_bytes(f"    show {_KEY}\n".encode())

    ids = apply_expression_patches(
        ["camp.rpy"], _keys("xxx/alien/alien3Eye.png"), tmp_path
    )

    assert ids == ()
    assert script.read_text(encoding="utf-8") == f"    show {_KEY}\n"


def test_adoption_keys_for_manifest_skips_registered_images() -> None:
    from types import SimpleNamespace

    manifest = SimpleNamespace(
        images=(
            SimpleNamespace(name="bgCave"),
            SimpleNamespace(name="you"),
        ),
        recipes=(
            SimpleNamespace(
                renderer="pillow",
                declaration_name="compose_xxx_alien_alien3Eye_png",
                image_name="xxx/alien/alien3Eye.png",
            ),
            SimpleNamespace(
                renderer="pillow",
                declaration_name="bgCave",
                image_name="bgCave",
            ),
            SimpleNamespace(
                renderer="unresolved",
                declaration_name="",
                image_name="not/published.png",
            ),
        ),
    )

    keys = adoption_keys_for_manifest(manifest)

    assert set(keys) == {"xxx/alien/alien3Eye.png"}
    assert keys["xxx/alien/alien3Eye.png"] == adoption_key_for(
        "xxx/alien/alien3Eye.png"
    )
