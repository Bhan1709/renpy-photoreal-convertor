"""Contract tests for the AST harvesting that runs inside the Ren'Py probe."""

from __future__ import annotations

import ctypes
import json
import sys
import types
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

SOURCE = (
    Path(__file__).parents[1]
    / "src"
    / "converter"
    / "compose"
    / "runtime_probe"
    / "injected_probe.py"
)


class Show:
    pass


class Scene:
    pass


class Hide:
    pass


class Label:
    pass


class Python:
    pass


class PyCode:
    def __init__(self, source: str) -> None:
        self.source = source


def _node(kind: type, *, line: int, imspec: Any, filename: str = "script.rpy") -> Any:
    node = kind()
    node.filename = filename
    node.linenumber = line
    node.imspec = imspec
    node.name = ("script.rpy", 1, line)
    return node


def _python_node(source: str, *, line: int, pycode: bool = True) -> Any:
    node = _node(Python, line=line, imspec=())
    node.code = PyCode(source) if pycode else source
    return node


def load_probe(
    monkeypatch: pytest.MonkeyPatch,
    statements: Sequence[Any],
) -> dict[str, Any]:
    """Execute the injected probe source with a minimal fake Ren'Py runtime."""

    monkeypatch.delenv("RENPY_COMPOSE_PROBE_INPUT", raising=False)
    monkeypatch.delenv("RENPY_COMPOSE_PROBE_OUTPUT", raising=False)
    monkeypatch.delenv("RENPY_COMPOSE_PROGRESS_PATH", raising=False)

    ast_module = types.ModuleType("renpy.ast")
    ast_module.Show = Show
    ast_module.Scene = Scene
    ast_module.Hide = Hide
    ast_module.Label = Label
    ast_module.Python = Python

    game_module = types.ModuleType("renpy.game")
    game_module.script = types.SimpleNamespace(all_stmts=list(statements))

    renpy_module = types.ModuleType("renpy")
    renpy_module.ast = ast_module
    renpy_module.game = game_module
    renpy_module.config = types.SimpleNamespace(screen_width=1280, screen_height=720)

    monkeypatch.setitem(sys.modules, "renpy", renpy_module)
    monkeypatch.setitem(sys.modules, "renpy.ast", ast_module)
    monkeypatch.setitem(sys.modules, "renpy.game", game_module)

    namespace: dict[str, Any] = {"__name__": "__renpy_compose_probe_test__"}
    # The probe is source text copied into the game runtime; executing the
    # same source here is the only faithful way to test its helpers.
    exec(  # noqa: S102
        compile(SOURCE.read_text(encoding="utf-8"), str(SOURCE), "exec"), namespace
    )
    namespace["_ACTIVE_SCRIPTS"] = ("script.rpy",)
    return namespace


def test_probe_writes_progress_checkpoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    probe = load_probe(monkeypatch, [])
    checkpoint = tmp_path / "probe-progress.json"
    probe["_PROGRESS_PATH"] = str(checkpoint)
    probe["_PROGRESS_LAST"] = -1

    probe["_write_progress"](40)
    payload = json.loads(checkpoint.read_text(encoding="utf-8"))

    assert payload == {"completed": 40, "total": 100}


def test_dynamic_show_expression_is_skipped_without_type_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    node = _node(
        Show,
        line=12,
        imspec=(None, '"bg_" + time_of_day', "bg", [], None, None, []),
    )
    probe = load_probe(monkeypatch, [node])

    specs, _ = probe["_ast_show_specs"]()

    assert specs == []
    assert any(
        item.startswith("dynamic_expression_skipped:bg:") for item in probe["_DIAGNOSTICS"]
    )


def test_literal_show_expression_unwraps_the_quoted_operand(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Ren'Py's parser puts the source text (quotes included) in imspec[0].
    expression = '"bgs/playerCabin/broken/q1BrokenEv.jpg"'
    node = _node(
        Show,
        line=7643,
        imspec=((expression,), expression, None, [], None, None, []),
    )
    probe = load_probe(monkeypatch, [node])

    specs, _ = probe["_ast_show_specs"]()

    assert specs == [
        ("bgs/playerCabin/broken/q1BrokenEv.jpg", (), "script.rpy", 7643)
    ]
    assert not probe["_DIAGNOSTICS"]


@pytest.mark.parametrize("pycode", [True, False])
def test_literal_show_statement_captures_preceding_python_assignments(
    monkeypatch: pytest.MonkeyPatch, pycode: bool
) -> None:
    statements = [
        _python_node("amberOutfit = 1", line=10, pycode=pycode),
        _python_node("amberOutfit = 4.1\namberHair = 1", line=11, pycode=pycode),
        _node(Show, line=12, imspec=(("am", "ae6", "ab4", "am4"), [], None)),
    ]
    probe = load_probe(monkeypatch, statements)

    specs, states = probe["_ast_show_specs"]()

    assert specs == [("am", ("ae6", "ab4", "am4"), "script.rpy", 12)]
    assert states == [{"amberOutfit": 4.1, "amberHair": 1}]


def test_label_boundary_clears_preceding_python_assignments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statements = [
        _python_node("amberOutfit = 4.1", line=10),
        _node(Label, line=11, imspec=()),
        _node(Show, line=12, imspec=(("am",), [], None)),
    ]
    probe = load_probe(monkeypatch, statements)

    _, states = probe["_ast_show_specs"]()

    assert states == [{}]


def test_candidate_projection_uses_only_preceding_relevant_assignments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statements = [
        _python_node("amberOutfit = 4.1\nunrelated = 7", line=10),
        _node(Show, line=11, imspec=(("am", "ae6", "ab4", "am4"), [], None)),
    ]
    probe = load_probe(monkeypatch, statements)
    probe["_IMAGES"] = [
        {
            "name": "am",
            "kind": "layeredimage",
            "asset_paths": (),
            "layers": [
                {
                    "conditions": [
                        {"condition": "amberOutfit == 4.1"},
                        {"condition": "amberHair == 1"},
                    ]
                }
            ],
        }
    ]
    probe["_LAYERED_IMAGE_NAMES"] = {"am"}

    candidates = probe["_ast_candidate_proposals"]()

    assert len(candidates) == 1
    assert candidates[0]["source"] == "script.rpy:11"
    assert candidates[0]["store_projection"] == {"amberOutfit": 4.1}


def test_false_literal_assignment_is_kept_as_a_projection_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statements = [
        _python_node("penelopeTiara = False", line=10),
        _node(Show, line=11, imspec=(("pe", "pe9", "pm6"), [], None)),
    ]
    probe = load_probe(monkeypatch, statements)
    probe["_IMAGES"] = [
        {
            "name": "pe",
            "kind": "layeredimage",
            "asset_paths": (),
            "layers": [{"conditions": [{"condition": "penelopeTiara"}]}],
        }
    ]
    probe["_LAYERED_IMAGE_NAMES"] = {"pe"}

    candidates = probe["_ast_candidate_proposals"]()

    assert len(candidates) == 1
    assert candidates[0]["store_projection"] == {"penelopeTiara": False}


def test_expression_displayable_unwraps_a_quoted_literal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    requested: dict[str, str] = {}

    def fake_displayable(value: str) -> object:
        requested["value"] = value
        return object()

    easy = types.ModuleType("renpy.easy")
    easy.displayable = fake_displayable
    monkeypatch.setitem(sys.modules, "renpy.easy", easy)
    monkeypatch.setattr(sys.modules["renpy"], "easy", easy, raising=False)

    assert probe["_expression_displayable"]('"bgs/playerCabin/broken/q1BrokenEv.jpg"') is not None
    assert requested["value"] == "bgs/playerCabin/broken/q1BrokenEv.jpg"


def test_sticky_attributes_carry_across_consecutive_shows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _node(Show, line=10, imspec=(("eileen", "happy", "casual"), [], None))
    second = _node(Show, line=11, imspec=(("eileen", "sad"), [], None))
    probe = load_probe(monkeypatch, [_node(Label, line=1, imspec=()), first, second])
    probe["_IMAGES"] = [
        {
            "name": "eileen",
            "attribute_to_groups": {
                "happy": ("emotion",),
                "sad": ("emotion",),
                "casual": ("clothing",),
            },
        }
    ]

    specs, _ = probe["_ast_show_specs"]()

    assert specs == [
        ("eileen", ("happy", "casual"), "script.rpy", 10),
        ("eileen", ("sad", "casual"), "script.rpy", 11),
    ]


def test_hide_and_scene_clear_sticky_attributes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _node(Show, line=10, imspec=(("eileen", "happy", "casual"), [], None))
    hidden = _node(Hide, line=11, imspec=(("eileen",), [], None))
    after_hide = _node(Show, line=12, imspec=(("eileen", "sad"), [], None))
    after_scene = _node(Show, line=14, imspec=(("eileen", "shy"), [], None))
    probe = load_probe(
        monkeypatch,
        [
            first,
            hidden,
            after_hide,
            _node(Scene, line=13, imspec=None),
            after_scene,
        ],
    )
    probe["_IMAGES"] = [
        {
            "name": "eileen",
            "attribute_to_groups": {
                "happy": ("emotion",),
                "sad": ("emotion",),
                "shy": ("emotion",),
                "casual": ("clothing",),
            },
        }
    ]

    specs, _ = probe["_ast_show_specs"]()

    assert [item[1] for item in specs] == [
        ("happy", "casual"),
        ("sad",),
        ("shy",),
    ]


def test_unsupported_but_resolvable_stack_still_gets_a_dedupe_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class AtlTransformFake:
        def __init__(self) -> None:
            self.filename = "chars/eileen/happy.png"

    probe = load_probe(monkeypatch, [])

    key = probe["_stack_key_for"]({}, (), AtlTransformFake())

    assert key is not None
    stack_hash, stack = key
    assert len(stack_hash) == 64
    assert stack["host_capable"] is False
    assert stack["layers"][0]["path"] == "chars/eileen/happy.png"


def test_host_capable_stack_skips_the_runtime_pixel_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    probe["_RENDERER_POLICY"] = "capability"
    probe["_stack_key_for"] = lambda *_args: ("ab" * 32, {"host_capable": True})
    probe["_displayable_size"] = lambda *_args: [2, 2]
    called: list[object] = []

    def fail_render(*args: object) -> tuple[str, None, list[int], None, None]:
        called.append(args)
        return "ab" * 32, None, [2, 2], None, None

    probe["_render_pixel_hash"] = fail_render
    proof: dict[str, Any] = {
        "proof_id": "proof-1",
        "candidate_id": "candidate-1",
        "stack_hash": "",
        "resolved_stack": {},
        "output_size": None,
        "proof_image": None,
        "proof_sha256": None,
        "pixel_hash": None,
        "diagnostics": (),
        "displayable_identity": "identity",
        "selected_sources": ("chars/eileen/happy.png",),
    }

    updated = probe["_finish_proof"](
        {"candidate_id": "candidate-1", "diagnostics": ()}, proof, object(), [], []
    )

    proof_record = probe["_PROOFS"][0]

    assert called == []
    assert "pixel_proof_skipped_host_capable" in proof_record["diagnostics"]
    assert proof_record["proof_image"] is None
    assert proof_record["proof_sha256"] is None
    assert updated["proven"] is True


def test_saved_proof_png_records_the_byte_hash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    probe = load_probe(monkeypatch, [])
    payload = b"runtime-png-bytes"

    class FakeImage:
        @staticmethod
        def save(_surface: object, target: Any) -> None:
            Path(target).write_bytes(payload)

    probe["_pygame_module"] = lambda: types.SimpleNamespace(image=FakeImage())
    probe["_PROOF_DIR"] = str(tmp_path / "proofs")
    probe["_REQUEST"] = {"source_game_root": str(tmp_path)}
    surface = types.SimpleNamespace(get_size=lambda: (1, 1))

    relative, digest = probe["_save_proof_png"](surface, "proof-1")

    assert relative == "proofs/proof-1.png"
    assert digest == probe["_sha256_bytes"](payload)
    assert (tmp_path / "proofs" / "proof-1.png").read_bytes() == payload


def _fake_pixel_surface(values: Sequence[int]) -> Any:
    pixels = (ctypes.c_ubyte * len(values))(*values)
    return types.SimpleNamespace(
        _pixels_address=ctypes.addressof(pixels),
        lock=lambda: None,
        unlock=lambda: None,
    )


_BGRA_MASKS = (255, 255, 255, 255)
_BGRA_OFFSETS = (2, 1, 0, 3)
_CANONICAL_ROWS = bytes((3, 2, 1, 4, 7, 6, 5, 8))


def test_bulk_rgba_reorders_packed_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    probe = load_probe(monkeypatch, [])
    surface = _fake_pixel_surface((1, 2, 3, 4, 5, 6, 7, 8))

    result = probe["_bulk_surface_rgba"](
        surface, 2, 1, 4, 8, _BGRA_OFFSETS, _BGRA_MASKS
    )

    assert result == _CANONICAL_ROWS


def test_bulk_rgba_is_cross_checked_once(monkeypatch: pytest.MonkeyPatch) -> None:
    probe = load_probe(monkeypatch, [])
    surface = _fake_pixel_surface((1, 2, 3, 4, 5, 6, 7, 8))
    slow_calls: list[int] = []

    def slow(*_args: object) -> bytes:
        slow_calls.append(1)
        return _CANONICAL_ROWS

    probe["_pygame_rgba_bytes"] = lambda *_args: None
    probe["_slow_surface_rgba"] = slow
    probe["_FAST_RGBA_STATE"] = "unverified"

    first = probe["_surface_rgba_bytes"](
        surface, 2, 1, 4, 8, _BGRA_OFFSETS, _BGRA_MASKS
    )
    second = probe["_surface_rgba_bytes"](
        surface, 2, 1, 4, 8, _BGRA_OFFSETS, _BGRA_MASKS
    )

    assert first == _CANONICAL_ROWS
    assert second == _CANONICAL_ROWS
    assert slow_calls == [1]
    assert probe["_FAST_RGBA_STATE"] == "verified"


def test_probe_stats_include_stage_timings(monkeypatch: pytest.MonkeyPatch) -> None:
    probe = load_probe(monkeypatch, [])
    probe["_TIMER"] = types.SimpleNamespace(snapshot=lambda: {"extract_images": 12.5})

    assert probe["_stats"]()["timings_ms"] == {"extract_images": 12.5}


def test_proof_without_a_resolved_stack_hash_is_not_proven(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    probe["_stack_key_for"] = lambda *_args: None
    probe["_render_pixel_hash"] = lambda *_args: (
        "ab" * 32,
        None,
        [1, 1],
        None,
        None,
    )
    probe["_displayable_size"] = lambda *_args: [1, 1]
    proof: dict[str, Any] = {
        "proof_id": "proof-1",
        "candidate_id": "candidate-1",
        "stack_hash": "",
        "resolved_stack": {},
        "output_size": None,
        "proof_image": None,
        "pixel_hash": None,
        "diagnostics": (),
        "displayable_identity": "identity",
        "selected_sources": ("chars/eileen/happy.png",),
    }

    updated = probe["_finish_proof"](
        {"candidate_id": "candidate-1", "diagnostics": ()}, proof, object(), [], []
    )

    assert updated["proven"] is False
