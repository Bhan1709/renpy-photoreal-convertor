"""Tests for expression operand patching in the apply pass."""

from __future__ import annotations

from pathlib import Path

from converter.compose.apply_pass.script_patch import (
    apply_expression_patches,
    plan_expression_patches,
)
from converter.compose.runtime_manifest.schema import RewriteRecord


def _rewrite(
    statement_id: str,
    image_name: str,
    declaration_name: str,
    source_script: str = "camp.rpy",
    source_line: int = 1,
) -> RewriteRecord:
    return RewriteRecord(
        statement_id=statement_id,
        image_name=image_name,
        declaration_name=declaration_name,
        recipe_id="abc123",
        source_script=source_script,
        source_line=source_line,
        attributes=(),
        guard="pillow_exact",
        kind="override",
        declaration_hash="",
        character_ids=(),
        metadata={},
    )


def test_patched_line_simple() -> None:
    from converter.compose.apply_pass.script_patch import _patched_line

    result = _patched_line(
        '    show expression "xxx/alien/alien3Eye.png"\n',
        "xxx alien alien3Eye png",
    )
    assert result == '    show xxx alien alien3Eye png\n'


def test_patched_line_with_colon() -> None:
    from converter.compose.apply_pass.script_patch import _patched_line

    result = _patched_line(
        '        show expression "gui/stump.png":\n',
        "gui stump png",
    )
    assert result == '        show gui stump png:\n'


def test_patched_line_with_at_clause() -> None:
    from converter.compose.apply_pass.script_patch import _patched_line

    result = _patched_line(
        '    show expression "chars/player/armL/whiskey.png" at le\n',
        "chars player armL whiskey png",
    )
    assert result == '    show chars player armL whiskey png at le\n'


def test_patched_line_bare_expression_returns_none() -> None:
    from converter.compose.apply_pass.script_patch import _patched_line

    assert _patched_line('    show expression youarebeing:\n', "youarebeing") is None


def test_patched_line_already_patched_returns_none() -> None:
    from converter.compose.apply_pass.script_patch import _patched_line

    assert _patched_line('    show xxx alien alien3Eye png\n', "xxx alien alien3Eye png") is None


def test_patched_line_non_expression_returns_none() -> None:
    from converter.compose.apply_pass.script_patch import _patched_line

    assert _patched_line('    show xxx alien alien3Eye png\n', "xxx alien alien3Eye png") is None


def test_plan_expression_patches_empty() -> None:
    targets, expected, ids = plan_expression_patches([], Path("."))
    assert targets == {}
    assert expected == {}
    assert ids == ()


def test_plan_expression_patches_no_source_script() -> None:
    targets, expected, ids = plan_expression_patches(
        [_rewrite("s1", "foo.png", "foo png", source_script="")], Path(".")
    )
    assert targets == {}
    assert expected == {}
    assert ids == ()


def test_plan_expression_patches_missing_script() -> None:
    targets, expected, ids = plan_expression_patches(
        [_rewrite("s1", "foo.png", "foo png", source_script="missing.rpy")], Path(".")
    )
    assert targets == {}
    assert expected == {}
    assert ids == ()


def test_plan_expression_patches_matching_line(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_bytes(b'    show expression "xxx/alien/alien3Eye.png"\n')

    rewrite = _rewrite(
        "stmt-alien-eye",
        "xxx/alien/alien3Eye.png",
        "xxx alien alien3Eye png",
        source_script="camp.rpy",
        source_line=1,
    )
    targets, expected, ids = plan_expression_patches([rewrite], tmp_path)

    assert script in targets
    assert targets[script] == b'    show xxx alien alien3Eye png\n'
    assert expected[script] == b'    show expression "xxx/alien/alien3Eye.png"\n'
    assert ids == ("stmt-alien-eye",)


def test_plan_expression_patches_non_matching_line(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_text('    show xxx alien alien3Eye png\n', encoding="utf-8")

    rewrite = _rewrite(
        "stmt-alien-eye",
        "xxx/alien/alien3Eye.png",
        "xxx alien alien3Eye png",
        source_script="camp.rpy",
        source_line=1,
    )
    targets, expected, ids = plan_expression_patches([rewrite], tmp_path)

    assert targets == {}
    assert expected == {}
    assert ids == ()


def test_plan_expression_patches_idempotent(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    original = b'    show xxx alien alien3Eye png\n'
    script.write_bytes(original)

    rewrite = _rewrite(
        "stmt-alien-eye",
        "xxx/alien/alien3Eye.png",
        "xxx alien alien3Eye png",
        source_script="camp.rpy",
        source_line=1,
    )
    targets, expected, ids = plan_expression_patches([rewrite], tmp_path)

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

    rewrites = [
        _rewrite(
            "stmt-alien-eye",
            "xxx/alien/alien3Eye.png",
            "xxx alien alien3Eye png",
            source_script="camp.rpy",
            source_line=1,
        ),
        _rewrite(
            "stmt-stump",
            "gui/stump.png",
            "gui stump png",
            source_script="camp.rpy",
            source_line=2,
        ),
        _rewrite(
            "stmt-mining-bg",
            "gui/mining/bg.jpg",
            "gui mining bg jpg",
            source_script="work.rpy",
            source_line=1,
        ),
    ]
    targets, _expected, ids = plan_expression_patches(rewrites, tmp_path)

    assert len(targets) == 2
    assert targets[script_a] == (
        b'    show xxx alien alien3Eye png\n'
        b'    show gui stump png:\n'
    )
    assert targets[script_b] == b'        show gui mining bg jpg\n'
    assert sorted(ids) == ["stmt-alien-eye", "stmt-mining-bg", "stmt-stump"]


def test_plan_expression_patches_out_of_range_line(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_text("label start:\n    pass\n", encoding="utf-8")

    rewrite = _rewrite(
        "stmt-missing",
        "foo.png",
        "foo png",
        source_script="camp.rpy",
        source_line=99,
    )
    targets, expected, ids = plan_expression_patches([rewrite], tmp_path)

    assert targets == {}
    assert expected == {}
    assert ids == ()


def test_apply_expression_patches_writes_files(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_text('    show expression "xxx/alien/alien3Eye.png"\n', encoding="utf-8")

    rewrite = _rewrite(
        "stmt-alien-eye",
        "xxx/alien/alien3Eye.png",
        "xxx alien alien3Eye png",
        source_script="camp.rpy",
        source_line=1,
    )
    ids = apply_expression_patches([rewrite], tmp_path)

    assert ids == ("stmt-alien-eye",)
    assert script.read_text(encoding="utf-8") == "    show xxx alien alien3Eye png\n"


def test_apply_expression_patches_idempotent(tmp_path: Path) -> None:
    script = tmp_path / "camp.rpy"
    script.write_text('    show xxx alien alien3Eye png\n', encoding="utf-8")

    rewrite = _rewrite(
        "stmt-alien-eye",
        "xxx/alien/alien3Eye.png",
        "xxx alien alien3Eye png",
        source_script="camp.rpy",
        source_line=1,
    )
    ids = apply_expression_patches([rewrite], tmp_path)

    assert ids == ()
    assert script.read_text(encoding="utf-8") == "    show xxx alien alien3Eye png\n"
