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


class If:
    pass


class Define:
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


def _if_node(entries: Sequence[tuple[str, Sequence[Any]]], *, line: int) -> Any:
    node = _node(If, line=line, imspec=())
    node.entries = [(condition, list(block)) for condition, block in entries]
    node.next = []
    return node


def _layered_image(name: str, *conditions: str) -> dict[str, Any]:
    return {
        "name": name,
        "kind": "layeredimage",
        "asset_paths": (),
        "layers": [
            {"conditions": [{"condition": item} for item in conditions]}
        ],
    }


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
    ast_module.If = If
    ast_module.Define = Define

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
    namespace["_PROGRESS_LAST"] = -1
    namespace["_PROGRESS_LAST_DETAIL"] = ""
    return namespace


def test_probe_writes_progress_checkpoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    probe = load_probe(monkeypatch, [])
    checkpoint = tmp_path / "probe-progress.json"
    probe["_PROGRESS_PATH"] = str(checkpoint)
    probe["_PROGRESS_LAST"] = -1
    probe["_PROGRESS_LAST_DETAIL"] = ""

    probe["_write_progress"](40)
    payload = json.loads(checkpoint.read_text(encoding="utf-8"))

    assert payload == {"completed": 40, "total": 100}


def test_probe_progress_detail_updates_at_same_percent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    probe = load_probe(monkeypatch, [])
    checkpoint = tmp_path / "probe-progress.json"
    probe["_PROGRESS_PATH"] = str(checkpoint)
    probe["_PROGRESS_LAST"] = -1
    probe["_PROGRESS_LAST_DETAIL"] = ""

    probe["_write_progress"](40, detail="renderer:starting")
    assert json.loads(checkpoint.read_text(encoding="utf-8")) == {
        "completed": 40,
        "total": 100,
        "detail": "renderer:starting",
    }

    probe["_write_progress"](40, detail="renderer:started")
    assert json.loads(checkpoint.read_text(encoding="utf-8")) == {
        "completed": 40,
        "total": 100,
        "detail": "renderer:started",
    }


def test_probe_progress_keeps_detail_when_omitted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    probe = load_probe(monkeypatch, [])
    checkpoint = tmp_path / "probe-progress.json"
    probe["_PROGRESS_PATH"] = str(checkpoint)
    probe["_PROGRESS_LAST"] = -1
    probe["_PROGRESS_LAST_DETAIL"] = ""

    probe["_write_progress"](40, detail="renderer:started")
    probe["_write_progress"](40)

    assert json.loads(checkpoint.read_text(encoding="utf-8")) == {
        "completed": 40,
        "total": 100,
        "detail": "renderer:started",
    }


def test_probe_manifest_json_is_compact(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    probe = load_probe(monkeypatch, [])
    output = tmp_path / "manifest.json"
    payload = {"z": 1, "a": {"label": "é"}, "n": [True, None]}

    probe["_write_manifest"](payload, str(output))
    raw = output.read_bytes()

    assert raw == b'{"a":{"label":"\xc3\xa9"},"n":[true,null],"z":1}\n'
    assert json.loads(raw) == payload


def test_start_renderer_publishes_fine_grained_checkpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    calls: list[tuple[int, str]] = []
    probe["_write_progress"] = lambda completed, total=None, detail=None: calls.append(
        (int(completed), str(detail))
    )

    renpy = probe["renpy"]

    class FakeInterface:
        def __init__(self) -> None:
            renpy.game.interface = self

        def start(self) -> None:
            calls.append((-1, "interface.start"))

    renpy.game.interface = None
    renpy.display = types.SimpleNamespace(
        core=types.SimpleNamespace(Interface=FakeInterface)
    )

    probe["_start_renderer"]()

    assert calls == [
        (18, "renderer:enter"),
        (18, "renderer:interface_constructing"),
        (18, "renderer:interface_constructed"),
        (19, "renderer:starting"),
        (-1, "interface.start"),
        (19, "renderer:started"),
    ]
    assert probe["_RENDERER_STARTED"] is True
    assert probe["_RENDERER_MODE"] == "proof"


def test_probe_prepares_interface_without_starting_the_renderer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    calls: list[tuple[int, str]] = []
    probe["_write_progress"] = lambda completed, total=None, detail=None: calls.append(
        (int(completed), str(detail))
    )

    renpy = probe["renpy"]

    class FakeInterface:
        def __init__(self) -> None:
            renpy.game.interface = self
            calls.append((-1, "interface.constructed"))

        def start(self) -> None:
            calls.append((-1, "interface.start"))

    renpy.game.interface = None
    renpy.display = types.SimpleNamespace(
        core=types.SimpleNamespace(Interface=FakeInterface)
    )

    probe["_construct_interface"]()
    probe["_construct_interface"]()

    assert probe["_RENDERER_PREPARED"] is True
    assert probe["_RENDERER_STARTED"] is False
    assert calls == [
        (18, "renderer:enter"),
        (18, "renderer:interface_constructing"),
        (-1, "interface.constructed"),
        (18, "renderer:interface_constructed"),
    ]


def test_render_pixel_hash_starts_the_renderer_lazily(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    starts: list[int] = []

    def fake_start() -> None:
        starts.append(1)
        probe["_RENDERER_STARTED"] = True

    probe["_start_renderer"] = fake_start
    probe["_RENDERER_STARTED"] = False
    probe["renpy"].display = types.SimpleNamespace(
        draw=object(), render=types.SimpleNamespace(render=lambda *_args: None)
    )

    result = probe["_render_pixel_hash"](object(), (2, 2), None)

    assert starts == [1]
    assert result == (None, "render_tree_unavailable", None, "", "")


def test_dynamic_show_expression_is_skipped_without_type_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    node = _node(
        Show,
        line=12,
        imspec=(None, '"bg_" + time_of_day', "bg", [], None, None, []),
    )
    probe = load_probe(monkeypatch, [node])

    specs, _, _ = probe["_ast_show_specs"]()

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

    specs, _, _ = probe["_ast_show_specs"]()

    assert specs == [
        ("bgs/playerCabin/broken/q1BrokenEv.jpg", (), "script.rpy", 7643, False)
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

    specs, states, _ = probe["_ast_show_specs"]()

    assert specs == [("am", ("ae6", "ab4", "am4"), "script.rpy", 12, False)]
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

    _, states, _ = probe["_ast_show_specs"]()

    assert states == [{}]


def test_scene_image_excluded_by_background_prefixes_is_diagnosed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = _node(Scene, line=17, imspec=(("bg_hall",), [], None))
    show = _node(Show, line=18, imspec=(("bg_hall",), [], None))
    probe = load_probe(monkeypatch, [scene, show])
    probe["_SCOPE"] = {
        "include_layered": True,
        "background_prefixes": ("bgs/",),
    }
    probe["_IMAGES"] = [
        {
            "name": "bg_hall",
            "kind": "image",
            "asset_paths": ("chars/bg_hall.png",),
        }
    ]
    probe["_LAYERED_IMAGE_NAMES"] = set()

    assert probe["_ast_candidate_proposals"]() == []
    assert [
        item
        for item in probe["_DIAGNOSTICS"]
        if item.startswith("scope_scene_excluded_by_background_prefixes:")
    ] == ["scope_scene_excluded_by_background_prefixes:bg_hall:script.rpy:17"]


def test_in_scope_scene_image_has_no_scope_coverage_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = _node(Scene, line=21, imspec=(("bg_hall",), [], None))
    probe = load_probe(monkeypatch, [scene])
    probe["_SCOPE"] = {
        "include_layered": True,
        "background_prefixes": ("bgs/",),
    }
    probe["_IMAGES"] = [
        {
            "name": "bg_hall",
            "kind": "image",
            "asset_paths": ("bgs/hall.png",),
        }
    ]
    probe["_LAYERED_IMAGE_NAMES"] = set()

    candidates = probe["_ast_candidate_proposals"]()

    assert len(candidates) == 1
    assert not any(
        item.startswith("scope_scene_excluded_by_background_prefixes:")
        for item in probe["_DIAGNOSTICS"]
    )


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
    projections = [dict(item["store_projection"]) for item in candidates]

    assert candidates[0]["source"] == "script.rpy:11"
    assert candidates[0]["store_projection"] == {"amberOutfit": 4.1}
    assert {"amberOutfit": 4.1, "amberHair": 1} in projections
    assert any("threshold_fuzz" in item["diagnostics"] for item in candidates)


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
    projections = [dict(item["store_projection"]) for item in candidates]

    assert candidates[0]["store_projection"] == {"penelopeTiara": False}
    assert {"penelopeTiara": True} in projections


def test_branch_equality_is_projected_even_for_an_unrelated_image_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A layered image can be shown only inside ``if randomPuzzle == 3`` while
    # its own layers read ``tile1Status``.  Both facts are needed to prove the
    # stack; neither may be guessed from a runtime default.
    assignment = _python_node("tile1Status = 1", line=12)
    show = _node(Show, line=13, imspec=(("tile1",), [], None))
    branch = _if_node([("randomPuzzle == 3", [assignment, show])], line=11)
    probe = load_probe(monkeypatch, [branch, assignment, show])
    probe["_IMAGES"] = [
        {
            "name": "tile1",
            "kind": "layeredimage",
            "asset_paths": (),
            "layers": [
                {
                    "conditions": [
                        {"condition": "randomPuzzle == 3 and tile1Status == 1"}
                    ]
                }
            ],
        }
    ]
    probe["_LAYERED_IMAGE_NAMES"] = {"tile1"}

    candidates = probe["_ast_candidate_proposals"]()

    assert len(candidates) == 1
    assert candidates[0]["store_projection"] == {
        "randomPuzzle": 3,
        "tile1Status": 1,
    }
    assert any(
        item.startswith("branch_projection:") for item in candidates[0]["diagnostics"]
    )


def test_branch_constraints_do_not_re_walk_if_successors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CountingNext(list[Any]):
        def __init__(self, values: Sequence[Any]) -> None:
            super().__init__(values)
            self.iterations = 0

        def __iter__(self) -> Any:
            self.iterations += 1
            return super().__iter__()

    first_show = _node(Show, line=13, imspec=(("tile1",), [], None))
    second_show = _node(Show, line=15, imspec=(("tile2",), [], None))
    tail = _node(Show, line=17, imspec=(("tile3",), [], None))
    first = _if_node([("tile1Status == 1", [first_show])], line=11)
    second = _if_node([("tile2Status == 2", [second_show])], line=14)
    successors = CountingNext([tail])
    first.next = successors
    second.next = successors

    probe = load_probe(monkeypatch, [first, first_show, second, second_show, tail])
    constraints = probe["_ast_branch_constraints"](
        [first, first_show, second, second_show, tail], (If,)
    )

    assert constraints[id(first_show)] == {"tile1Status": 1}
    assert constraints[id(second_show)] == {"tile2Status": 2}
    assert successors.iterations == 0


def test_branch_condition_uses_only_exact_equality(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    show = _node(Show, line=13, imspec=(("tile1",), [], None))
    branch = _if_node(
        [("tile1Status % 2 != 0 and randomPuzzle == 1", [show])], line=11
    )
    probe = load_probe(monkeypatch, [branch, show])
    probe["_IMAGES"] = [
        {
            "name": "tile1",
            "kind": "layeredimage",
            "asset_paths": (),
            "layers": [
                {
                    "conditions": [
                        {"condition": "randomPuzzle == 1 and tile1Status == 1"}
                    ]
                }
            ],
        }
    ]
    probe["_LAYERED_IMAGE_NAMES"] = {"tile1"}

    candidates = probe["_ast_candidate_proposals"]()
    projections = [dict(item["store_projection"]) for item in candidates]

    assert candidates[0]["store_projection"] == {"randomPuzzle": 1}
    assert {"randomPuzzle": 1, "tile1Status": 1} in projections
    assert any(
        item.startswith("branch_projection:") for item in candidates[0]["diagnostics"]
    )


def test_threshold_condition_proposes_boundary_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    show = _node(Show, line=4, imspec=(("room",), [], None))
    probe = load_probe(monkeypatch, [show])
    probe["_IMAGES"] = [_layered_image("room", "stage >= 23")]
    probe["_LAYERED_IMAGE_NAMES"] = {"room"}

    candidates = probe["_ast_candidate_proposals"]()
    projections = [dict(item["store_projection"]) for item in candidates]

    assert {"stage": 23} in projections
    assert {"stage": 22} in projections
    assert any(
        "threshold_fuzz_arm" in item["diagnostics"] for item in candidates
    )
    assert any(
        "threshold_fuzz_boundary" in item["diagnostics"] for item in candidates
    )


def test_chained_threshold_condition_proposes_both_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    show = _node(Show, line=6, imspec=(("room",), [], None))
    probe = load_probe(monkeypatch, [show])
    probe["_IMAGES"] = [_layered_image("room", "17 <= stage <= 22")]
    probe["_LAYERED_IMAGE_NAMES"] = {"room"}

    projections = [
        dict(item["store_projection"])
        for item in probe["_ast_candidate_proposals"]()
    ]

    assert {"stage": 17} in projections
    assert {"stage": 22} in projections


def test_threshold_domains_are_typed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    requirements = probe["_condition_requirements"](
        "mode <= 'night' and ready != True and stage <= 5"
    )

    assert requirements == (
        ("mode", "<=", "night"),
        ("ready", "!=", True),
        ("stage", "<=", 5),
    )
    domains = probe["_threshold_domains"](
        (requirements,), ("mode", "ready", "stage")
    )

    assert domains == {
        "mode": ("night", "night0"),
        "ready": (True, False),
        "stage": (5, 6),
    }


def test_threshold_parser_rejects_unsupported_operators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    expressions = (
        "stage % 2 == 1",
        "not stage",
        "stage in (1, 2)",
        "stage == other",
        "stage >= 3 or ready",
        "stage >= 3 + 1",
        "stage >= '{mode}'",
        "stage >= 'prefix[0]'",
    )

    for expression in expressions:
        assert probe["_condition_requirements"](expression) is None


def test_unsupported_threshold_expression_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    show = _node(Show, line=9, imspec=(("room",), [], None))
    probe = load_probe(monkeypatch, [show])
    probe["_IMAGES"] = [
        _layered_image("room", "stage_is_late(stage) or stage >= 3")
    ]
    probe["_LAYERED_IMAGE_NAMES"] = {"room"}

    candidates = probe["_ast_candidate_proposals"]()

    assert [dict(item["store_projection"]) for item in candidates] == [{}]
    assert any(
        item.startswith("unsupported_threshold_condition:room:")
        for item in probe["_DIAGNOSTICS"]
    )


def test_threshold_fuzz_budgets_are_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    show = _node(Show, line=12, imspec=(("room",), [], None))
    probe = load_probe(monkeypatch, [show])
    conditions = tuple(
        f"stage{index} >= {index}" for index in range(12)
    )
    probe["_IMAGES"] = [_layered_image("room", *conditions)]
    probe["_LAYERED_IMAGE_NAMES"] = {"room"}

    candidates = probe["_ast_candidate_proposals"]()
    fuzz = [
        item for item in candidates if "threshold_fuzz" in item["diagnostics"]
    ]

    assert len(fuzz) <= probe["_MAX_FUZZ_PROJECTIONS_PER_IMAGE"]
    assert any(
        item == "threshold_fuzz_budget_exceeded:room"
        for item in probe["_DIAGNOSTICS"]
    )
    requirements = probe["_condition_requirements"](
        "stage >= 1 and stage <= 9 and stage != 4 and stage == 7"
    )
    domains = probe["_threshold_domains"]((requirements,), ("stage",))
    assert len(domains["stage"]) <= probe["_MAX_FUZZ_VALUES_PER_VARIABLE"]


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

    specs, _, _ = probe["_ast_show_specs"]()

    assert specs == [
        ("eileen", ("happy", "casual"), "script.rpy", 10, False),
        ("eileen", ("sad", "casual"), "script.rpy", 11, False),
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

    specs, _, _ = probe["_ast_show_specs"]()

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


def test_only_condition_switch_shaped_wrappers_are_resolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])

    class Image:
        def __init__(self, path: str) -> None:
            self.filename = path

        def get_placement(self) -> tuple[object, ...]:
            return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, False)

    def condition_switch_show(st: float, at: object, arms: object, predict_all: object = None) -> tuple[object, None]:
        return arms[0][1], None  # type: ignore[index]

    class Wrapper:
        def __init__(self, function: object, arms: object) -> None:
            self.function = function
            self.args = (arms, None)
            self.kwargs: dict[str, object] = {}

    selected = Image("chars/eileen/happy.png")
    wrapper = Wrapper(
        condition_switch_show,
        [("True", selected)],
    )
    key = probe["_stack_key_for"]({}, (10, 10), wrapper)

    assert key is not None
    stack_hash, stack = key
    assert len(stack_hash) == 64
    assert stack["host_capable"] is True
    assert stack["condition_switch_resolved"] == 1
    assert stack["condition_switch_unresolved"] == 0
    assert stack["layers"][0]["path"] == "chars/eileen/happy.png"

    def other_callback(st: float, at: object, arms: object) -> tuple[object, None]:
        return arms[0][1], None  # type: ignore[index]

    class ArbitraryDynamic(Wrapper):
        pass

    arbitrary = ArbitraryDynamic(other_callback, [("True", selected)])
    unresolved_stack, supported = probe["_resolved_layer_stack"](arbitrary)

    assert supported is False
    assert unresolved_stack["host_capable"] is False
    assert unresolved_stack["condition_switch_resolved"] == 0


def test_resolved_stack_retains_repeated_source_layers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])

    class Image:
        def __init__(self, path: str) -> None:
            self.filename = path

        def get_placement(self) -> tuple[object, ...]:
            return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, False)

    class Stack:
        def __init__(self, children: Sequence[object]) -> None:
            self.children = children

    stack, supported = probe["_resolved_layer_stack"](
        Stack(
            (
                Image("chars/eileen/happy.png"),
                Image("chars/eileen/happy.png"),
            )
        )
    )

    assert supported is True
    assert [layer["path"] for layer in stack["layers"]] == [
        "chars/eileen/happy.png",
        "chars/eileen/happy.png",
    ]


def test_condition_switch_is_transparent_inside_a_static_ancestor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])

    class Image:
        def __init__(self, path: str) -> None:
            self.filename = path

        def get_placement(self) -> tuple[object, ...]:
            return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, False)

    def condition_switch_show(
        st: float, at: object, arms: object, predict_all: object = None
    ) -> tuple[object, None]:
        return arms[0][1], None  # type: ignore[index]

    class Wrapper:
        def __init__(self, function: object, arms: object) -> None:
            self.function = function
            self.args = (arms, None)
            self.kwargs: dict[str, object] = {}

    class Dynamic(Wrapper):
        pass

    class PositionWrapper:
        def __init__(self, child: object) -> None:
            self.child = child

        def visit(self) -> Any:
            return iter((self.child,))

    selected = Image("chars/eileen/happy.png")
    resolved = Dynamic(condition_switch_show, [("True", selected)])
    stack, supported = probe["_resolved_layer_stack"](PositionWrapper(resolved))

    assert supported is True
    assert stack["host_capable"] is True
    assert stack["condition_switch_resolved"] == 1
    assert stack["layers"][0]["path"] == "chars/eileen/happy.png"


def test_dynamic_condition_switch_arm_stays_tier_two(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])

    class Text:
        def __init__(self) -> None:
            self.text = "hello"

    def condition_switch_show(
        st: float, at: object, arms: object, predict_all: object = None
    ) -> tuple[object, None]:
        return arms[0][1], None  # type: ignore[index]

    class Wrapper:
        def __init__(self, function: object, arms: object) -> None:
            self.function = function
            self.args = (arms, None)
            self.kwargs: dict[str, object] = {}

    resolved = Wrapper(condition_switch_show, [("True", Text())])
    stack, supported = probe["_resolved_layer_stack"](resolved)

    assert supported is False
    assert stack["host_capable"] is False
    assert stack["condition_switch_resolved"] == 1


def test_placement_is_part_of_the_stack_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])

    class Image:
        def __init__(self, placement: tuple[float, ...]) -> None:
            self.filename = "chars/eileen/happy.png"
            self.placement = placement

        def get_placement(self) -> tuple[float, ...]:
            return self.placement

    default, default_supported = probe["_resolved_layer_stack"](
        Image((0.0, 0.0, 0.0, 0.0, 0.0, 0.0, False))
    )
    aligned, aligned_supported = probe["_resolved_layer_stack"](
        Image((0.0, 0.0, 0.5, 0.5, 0.0, 0.0, False))
    )

    assert default_supported is True
    assert default["placement_valid"] is True
    assert aligned_supported is False
    assert aligned["placement_valid"] is False
    assert default["placement_hash"] != aligned["placement_hash"]


def test_condition_switch_diagnostic_does_not_mark_the_proof_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    probe["_RENDERER_POLICY"] = "capability"
    probe["_stack_key_for"] = lambda *_args: (
        "ab" * 32,
        {
            "host_capable": True,
            "placement_valid": True,
            "placement_hash": "cd" * 32,
            "condition_switch_resolved": 1,
        },
    )
    probe["_displayable_size"] = lambda *_args: [2, 2]
    probe["_render_pixel_hash"] = lambda *_args: ("ef" * 32, None, [2, 2], None, None)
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
    record = probe["_PROOFS"][0]

    assert "condition_switch_resolved" in record["diagnostics"]
    assert record["pixel_hash"] == "ef" * 32
    assert updated["proven"] is True
    assert probe["_VALIDATION_OUTCOMES"]["condition_switch_proofs_retained"] == 1


def test_condition_switch_proofs_are_retained_during_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    probe["_RENDERER_POLICY"] = "capability"

    assert probe["_skip_host_pixel_proof"](
        {"host_capable": True, "condition_switch_resolved": 1}, "ab" * 32
    ) is False
    assert probe["_skip_host_pixel_proof"]({"host_capable": True}) is True


def _accepted_receipt(stack_hash: str, fingerprint: str) -> dict[str, object]:
    return {
        "accepted": True,
        "validation_mode": "validate",
        "probe_inputs_fingerprint": fingerprint,
        "validated_stack_hashes": [stack_hash],
        "proof_backed_host_matches": 1,
        "mismatches": 0,
        "outcomes": {"condition_switch_proof_backed_host_matches": 1},
    }


def test_optimized_skip_requires_a_current_matching_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    stack_hash = "ab" * 32
    stack = {"host_capable": True, "condition_switch_resolved": 1}
    probe["_RENDERER_POLICY"] = "capability"
    probe["_VALIDATION_MODE"] = "optimized"
    probe["_VALIDATION_FINGERPRINT"] = "11" * 32
    probe["_VALIDATION_RECEIPT"] = _accepted_receipt(stack_hash, "11" * 32)

    assert probe["_skip_host_pixel_proof"](stack, stack_hash) is True
    assert probe["_skip_host_pixel_proof"](stack, "cd" * 32) is False

    probe["_VALIDATION_FINGERPRINT"] = "22" * 32
    assert probe["_skip_host_pixel_proof"](stack, stack_hash) is False


def test_optimized_skip_rejects_incomplete_or_non_validate_receipts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    stack_hash = "ab" * 32
    stack = {"host_capable": True, "condition_switch_resolved": 1}
    probe["_VALIDATION_MODE"] = "optimized"
    probe["_VALIDATION_FINGERPRINT"] = "11" * 32
    probe["_VALIDATION_RECEIPT"] = _accepted_receipt(stack_hash, "11" * 32)

    probe["_VALIDATION_MODE"] = "validate"
    assert probe["_skip_host_pixel_proof"](stack, stack_hash) is False

    probe["_VALIDATION_MODE"] = "optimized"
    probe["_VALIDATION_RECEIPT"]["mismatches"] = 1
    assert probe["_skip_host_pixel_proof"](stack, stack_hash) is False

    probe["_VALIDATION_RECEIPT"] = _accepted_receipt(stack_hash, "11" * 32)
    probe["_VALIDATION_RECEIPT"]["proof_backed_host_matches"] = 0
    assert probe["_skip_host_pixel_proof"](stack, stack_hash) is False

    probe["_VALIDATION_RECEIPT"] = _accepted_receipt(stack_hash, "11" * 32)
    probe["_VALIDATION_RECEIPT"]["validation_mode"] = "optimized"
    assert probe["_skip_host_pixel_proof"](stack, stack_hash) is False


def test_current_receipt_is_preserved_in_the_probe_manifest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    renpy = probe["renpy"]
    renpy.version = "8.3"
    renpy.display = types.SimpleNamespace(
        draw=types.SimpleNamespace(info={"renderer": "sw"})
    )
    renpy.store = types.SimpleNamespace()
    stack_hash = "ab" * 32
    probe["_VALIDATION_MODE"] = "optimized"
    probe["_VALIDATION_FINGERPRINT"] = "11" * 32
    probe["_VALIDATION_RECEIPT"] = _accepted_receipt(stack_hash, "11" * 32)

    payload = probe["_build_manifest"]()
    receipt = payload["guards"]["condition_switch_validation"]

    assert receipt["accepted"] is True
    assert receipt["validation_mode"] == "validate"
    assert receipt["probe_inputs_fingerprint"] == "11" * 32
    assert receipt["validated_stack_hashes"] == [stack_hash]


def test_probe_inputs_are_echoed_into_the_probe_manifest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    renpy = probe["renpy"]
    renpy.version = "8.3"
    renpy.display = types.SimpleNamespace(
        draw=types.SimpleNamespace(info={"renderer": "sw"})
    )
    renpy.store = types.SimpleNamespace()
    contract = {
        "fingerprint": "ab" * 32,
        "assets_fingerprint": "cd" * 32,
    }
    probe["_PROBE_INPUTS"] = dict(contract)

    payload = probe["_build_manifest"]()

    assert payload["probe_inputs"] == contract


def test_validation_mode_is_bound_into_the_probe_manifest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    renpy = probe["renpy"]
    renpy.version = "8.3"
    renpy.display = types.SimpleNamespace(
        draw=types.SimpleNamespace(info={"renderer": "sw"})
    )
    renpy.store = types.SimpleNamespace()
    probe["_VALIDATION_MODE"] = "optimized"
    probe["_VALIDATION_OUTCOMES"]["condition_switch_proofs_retained"] = 2
    probe["_PROOFS"] = [
        {
            "stack_hash": "ab" * 32,
            "pixel_hash": "cd" * 32,
            "resolved_stack": {"condition_switch_resolved": 1},
        }
    ]

    payload = probe["_build_manifest"]()

    assert payload["determinism"]["validation_mode"] == "optimized"
    assert payload["guards"]["validation_mode"] == "optimized"
    receipt = payload["guards"]["condition_switch_validation"]
    assert receipt["accepted"] is False
    assert receipt["validation_mode"] == "optimized"
    assert receipt["validated_stack_hashes"] == ["ab" * 32]
    assert (
        payload["stats"]["validation_outcomes"][
            "condition_switch_proofs_retained"
        ]
        == 2
    )


def test_renderer_mode_is_bound_into_the_probe_manifest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    renpy = probe["renpy"]
    renpy.version = "8.3"
    renpy.display = types.SimpleNamespace(
        draw=types.SimpleNamespace(info={"renderer": "sw"})
    )
    renpy.store = types.SimpleNamespace()
    probe["_RENDERER_PREPARED"] = True
    probe["_RENDERER_MODE"] = "resolution_only"

    payload = probe["_build_manifest"]()

    assert payload["guards"]["renderer_mode"] == "resolution_only"
    assert payload["guards"]["renderer_started"] is False
    capabilities = payload["runtime"]["capabilities"]
    assert capabilities["renderer_mode"] == "resolution_only"
    assert capabilities["renderer_prepared"] is True
    assert capabilities["renderer_started"] is False


def test_fitted_layered_canvas_uses_the_runtime_selected_extent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    layered = types.SimpleNamespace(
        fixed_args={"xfit": True, "yfit": True},
        at=(),
        transform_args={},
    )
    stack = [
        ("L0", "body.png", [848, 1200], True),
        ("L1", "face.png", [700, 900], True),
    ]

    assert probe["_fitted_layered_canvas"](layered, stack) == [848, 1200]

    layered.fixed_args = {"xfit": False, "yfit": True}
    assert probe["_fitted_layered_canvas"](layered, stack) is None

    layered.fixed_args = {"xfit": True, "yfit": True}
    layered.transform_args = {"zoom": 2}
    assert probe["_fitted_layered_canvas"](layered, stack) is None

    layered.transform_args = {}
    inexact = [("L0", "body.png", [848, 1200], False)]
    assert probe["_fitted_layered_canvas"](layered, inexact) is None


def test_fitted_host_proof_records_the_selected_layer_canvas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    probe["_RENDERER_POLICY"] = "capability"
    seen: list[list[int] | None] = []

    def fake_key(
        _proof: dict[str, Any],
        _render_size: object,
        _displayable: object,
        canvas_size: list[int] | None = None,
    ) -> tuple[str, dict[str, bool]]:
        seen.append(canvas_size)
        return "ab" * 32, {"host_capable": True}

    probe["_stack_key_for"] = fake_key
    probe["_displayable_size"] = lambda *_args: [1920, 1080]

    def fail_render(*_args: object) -> tuple[str, None, list[int], None, None]:
        raise AssertionError("host-capable fitted proofs must not render pixels")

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
        {"candidate_id": "candidate-1", "diagnostics": ()},
        proof,
        object(),
        [],
        [],
        fit_size=[848, 1200],
    )
    proof_record = probe["_PROOFS"][0]

    assert seen == [[848, 1200]]
    assert proof_record["output_size"] == [848, 1200]
    assert updated["proven"] is True


def test_host_capable_asset_proof_uses_the_source_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    probe["_RENDERER_POLICY"] = "capability"
    probe["_stack_key_for"] = lambda *_args: ("ab" * 32, {"host_capable": True})
    probe["_displayable_size"] = lambda *_args: None

    def fail_render(*_args: object) -> tuple[str, None, list[int], None, None]:
        raise AssertionError("host-capable asset proofs must not render pixels")

    probe["_render_pixel_hash"] = fail_render

    class FakeAssetImage:
        filename = "bgs/forest/shadow.png"

        def load(self) -> Any:
            return types.SimpleNamespace(get_size=lambda: (878, 1080))

    proof: dict[str, Any] = {
        "proof_id": "proof-source-size",
        "candidate_id": "candidate-source-size",
        "stack_hash": "",
        "resolved_stack": {},
        "output_size": None,
        "proof_image": None,
        "proof_sha256": None,
        "pixel_hash": None,
        "diagnostics": (),
        "displayable_identity": "identity",
        "selected_sources": ("bgs/forest/shadow.png",),
    }

    updated = probe["_finish_proof"](
        {"candidate_id": "candidate-source-size", "diagnostics": ()},
        proof,
        FakeAssetImage(),
        [],
        [],
    )

    proof_record = probe["_PROOFS"][0]

    assert proof_record["output_size"] == [878, 1080]
    assert "source_size:878x1080" in proof_record["diagnostics"]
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


class _FakeCharacter:
    def __init__(self, display_name: str, image_tag: str) -> None:
        self.name = (display_name,)
        self.image_tag = image_tag


def _install_character_runtime(
    monkeypatch: pytest.MonkeyPatch, values: dict[str, _FakeCharacter], tags: list[str]
) -> None:
    renpy = sys.modules["renpy"]

    character_module = types.ModuleType("renpy.character")
    character_module.Character = _FakeCharacter  # type: ignore[attr-defined]
    store_module = types.SimpleNamespace(Character=_FakeCharacter)

    python_module = types.ModuleType("renpy.python")
    python_module.store_dicts = {"store": values}  # type: ignore[attr-defined]

    display_module = types.ModuleType("renpy.display")
    image_module = types.ModuleType("renpy.display.image")
    image_module.get_available_image_tags = lambda: list(tags)  # type: ignore[attr-defined]
    image_module.list_images = list  # type: ignore[attr-defined]
    display_module.image = image_module  # type: ignore[attr-defined]

    exports_module = types.ModuleType("renpy.exports")
    exports_module.can_show = lambda _name: True  # type: ignore[attr-defined]

    monkeypatch.setattr(renpy, "store", store_module, raising=False)
    monkeypatch.setattr(renpy, "python", python_module, raising=False)
    monkeypatch.setattr(renpy, "display", display_module, raising=False)
    monkeypatch.setattr(renpy, "exports", exports_module, raising=False)
    monkeypatch.setitem(sys.modules, "renpy.character", character_module)
    monkeypatch.setitem(sys.modules, "renpy.python", python_module)
    monkeypatch.setitem(sys.modules, "renpy.display", display_module)
    monkeypatch.setitem(sys.modules, "renpy.display.image", image_module)
    monkeypatch.setitem(sys.modules, "renpy.exports", exports_module)


def test_character_harvest_separates_variable_aliases_from_image_tags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captain = _FakeCharacter("Captain", "sc")
    scarlet = _FakeCharacter("Scarlet", "sc")
    carmen = _FakeCharacter("Carmen", "ca")
    show_ca = _node(Show, line=10, imspec=(("ca", "happy"), [], None))
    show_sc = _node(Show, line=11, imspec=(("sc", "happy"), [], None))
    probe = load_probe(monkeypatch, [show_ca, show_sc])
    _install_character_runtime(
        monkeypatch,
        {"ca": captain, "scarlet": scarlet, "carmen": carmen},
        ["ca", "sc"],
    )

    probe["_CHARACTER_MAP"] = {}
    probe["_HARVEST_AST_USAGES"] = True
    probe["_harvest_characters"]()

    aliases = {
        (item["alias"], item["alias_kind"]): item["character_id"]
        for item in probe["_CHARACTER_ALIASES"]
    }
    assert aliases[("ca", "store_variable")] == "captain"
    assert aliases[("ca", "image_tag")] == "carmen"
    assert probe["_IMAGE_TAG_CHARACTERS"] == {"ca": ("carmen",)}
    assert probe["_SHOW_CHARACTERS"][("script.rpy", 10)] == ("carmen",)
    assert ("script.rpy", 11) not in probe["_SHOW_CHARACTERS"]
    captain_record = next(
        item for item in probe["_CHARACTERS"] if item["character_id"] == "captain"
    )
    scarlet_record = next(
        item for item in probe["_CHARACTERS"] if item["character_id"] == "scarlet"
    )
    assert captain_record["status"] == "ambiguous"
    assert scarlet_record["status"] == "ambiguous"
    assert "ambiguous_alias:sc" in captain_record["diagnostics"]
    assert "ambiguous_alias:sc" in scarlet_record["diagnostics"]


def test_character_harvest_includes_ast_defined_characters_past_the_store_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    late = _FakeCharacter("Late", "la")
    define = Define()
    define.filename = "script.rpy"
    define.linenumber = 77
    define.varname = "late"
    define.store = "store"
    filler = {f"filler_{index}": index for index in range(250)}
    values = {**filler, "late": late}

    probe = load_probe(monkeypatch, [define])
    _install_character_runtime(monkeypatch, values, ["la"])
    probe["_CHARACTER_MAP"] = {}
    probe["_HARVEST_AST_USAGES"] = True

    probe["_harvest_characters"]()

    records = {
        item["character_id"]: item
        for item in probe["_CHARACTERS"]
    }
    assert "late" in records
    record = records["late"]
    assert record["display_name"] == "Late"
    assert record["status"] == "runtime"
    assert record["image_tags"] == ("la",)
    assert record["source_file"] == "script.rpy"
    assert record["source_line"] == 77
    assert any(
        item["alias"] == "late" and item["character_id"] == "late"
        for item in probe["_CHARACTER_ALIASES"]
    )


def _record_fake_usage(
    probe: dict[str, Any],
    kwargs: dict[str, Any],
    image_tag_characters: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, Any]:
    probe["_statement_loc"] = lambda: ("script.rpy", 7)
    probe["_scene_snapshot"] = lambda: ((), (), [])
    probe["_safe_store"] = lambda *_args: {}
    probe["_USAGES"] = []
    probe["_USAGE_BY_ID"] = {}
    probe["_MAX_USAGES"] = 10
    probe["_SHOW_CHARACTERS"] = {}
    probe["_IMAGE_TAG_CHARACTERS"] = (
        {"ca": ("carmen",)} if image_tag_characters is None else image_tag_characters
    )
    probe["_IMAGES"] = []
    probe["_CURRENT_CANDIDATE_ID"] = "candidate-1"
    probe["_CURRENT_STATEMENT"] = ("show", "script.rpy", 7)
    probe["_record_usage"]("show", (), kwargs)
    return probe["_USAGES"][0]


def test_usage_fallback_uses_the_image_tag_of_a_full_image_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    probe["_IMAGE_NAMES"] = {"ca/happy"}

    usage = _record_fake_usage(probe, {"name": ("ca", "happy")})

    assert usage["image_name"] == "ca/happy"
    assert usage["character_ids"] == ["carmen"]


def test_usage_fallback_honors_an_explicit_as_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    probe["_IMAGE_NAMES"] = {"other/happy"}

    usage = _record_fake_usage(probe, {"name": ("other", "happy"), "tag": "ca"})

    assert usage["image_name"] == "other/happy"
    assert usage["character_ids"] == ["carmen"]


def test_ambiguous_image_tag_is_not_auto_associated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    probe["_IMAGE_NAMES"] = {"sc/happy"}

    usage = _record_fake_usage(probe, {"name": ("sc", "happy")}, {})

    assert usage["image_name"] == "sc/happy"
    assert usage["character_ids"] == []


def test_candidate_layer_queries_the_runtime_default_for_the_image_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    queries: list[tuple[Any, Any]] = []

    def fake_default_layer(layer: Any, tag: Any) -> str:
        queries.append((layer, tag))
        return "custom"

    probe["renpy"].exports = types.SimpleNamespace(default_layer=fake_default_layer)

    assert probe["_candidate_layer"](("hero", "smile")) == "custom"
    assert queries == [(None, "hero")]

    assert probe["_candidate_layer"](()) == "master"
    assert queries == [(None, "hero")]


def test_simulate_usages_uses_the_explicit_candidate_layer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe = load_probe(monkeypatch, [])
    calls: list[tuple[Any, ...]] = []
    probe["_MAX_USAGES"] = 1
    probe["_PROOF_CANDIDATES"] = [
        {
            "candidate_id": "candidate-1",
            "compositor": "layeredimage",
            "image_name": "hero/happy",
            "attributes": ["smile"],
            "source": "script.rpy:7",
            "store_projection": {},
        }
    ]
    probe["_write_progress"] = lambda *_args, **_kwargs: None
    probe["_set_store_projection"] = lambda *_args: {}
    probe["_restore_store"] = lambda *_args: None
    probe["_find_registered_image"] = lambda _name: ("hero/happy", object())
    probe["_candidate_layer"] = lambda _name: "custom"
    probe["_front_loaded_progress"] = lambda base, _span, _index, _total: base
    probe["_diagnose"] = lambda *_args: None
    probe["_failure"] = lambda code, exc: pytest.fail(f"{code}: {exc}")

    renpy = probe["renpy"]
    renpy.game.context = lambda: types.SimpleNamespace(init_phase=True)
    renpy.exports = types.SimpleNamespace(
        scene=lambda layer: calls.append(("scene", layer)),
        hide=lambda name: calls.append(("hide", name)),
    )
    renpy.config.show = lambda **kwargs: calls.append(
        ("show", kwargs["layer"], kwargs["name"])
    )

    probe["_simulate_usages"]()

    assert calls == [
        ("scene", "custom"),
        ("show", "custom", ("hero", "happy", "smile")),
        ("hide", "hero happy"),
    ]


class FakeRollbackLog:
    def __init__(self) -> None:
        self.calls: list[bool] = []
        self.checkpointing_suspended = False
        self.current = types.SimpleNamespace(not_greedy=False)

    def suspend_checkpointing(self, flag: bool) -> None:
        self.calls.append(flag)
        self.checkpointing_suspended = flag


def _install_script_play_audit_fixture(
    probe: dict[str, Any],
    *,
    with_candidate: bool = True,
) -> tuple[Any, FakeRollbackLog, Any, list[tuple[Any, ...]]]:
    renpy = probe["renpy"]
    store = types.ModuleType("renpy.store")
    store.stage = 0
    store.unrelated = 9
    renpy.store = store

    scene_lists = types.SimpleNamespace(
        layers={"master": [object()], "transient": []}
    )
    context = types.SimpleNamespace(
        init_phase=True,
        scene_lists=scene_lists,
        force_checkpoint=True,
    )
    log = FakeRollbackLog()
    renpy.game.context = lambda: context
    renpy.game.contexts = [context]
    renpy.game.log = log

    calls: list[tuple[Any, ...]] = []

    def record_show(**kwargs: Any) -> None:
        calls.append(("show", kwargs["layer"], kwargs["name"]))
        probe["_record_usage"]("show", (), kwargs)

    renpy.config.show = record_show
    renpy.exports = types.SimpleNamespace(
        scene=lambda *args: calls.append(("scene", args)),
        hide=lambda name: calls.append(("hide", name)),
    )
    probe["_find_registered_image"] = lambda name: (name, object())
    probe["_candidate_layer"] = lambda _name: "master"
    probe["_scene_snapshot"] = lambda: (("master:hero",), ("stack",), [])
    probe["_write_progress"] = lambda *_args, **_kwargs: None

    probe["_IMAGES"] = [_layered_image("hero", "stage >= 3")]
    probe["_LAYERED_IMAGE_NAMES"] = {"hero"}
    probe["_SCRIPT_PLAY_AUDIT"] = True
    probe["_SCRIPT_PLAY_AUDIT_MAX_STATEMENTS"] = 10
    probe["_SCRIPT_PLAY_STATEMENTS"] = 0
    probe["_SCRIPT_PLAY_OBSERVATIONS"] = []
    probe["_SCRIPT_PLAY_MISSING"] = set()
    probe["_CURRENT_CANDIDATE_ID"] = "before"
    probe["_CURRENT_STATEMENT"] = ("before", "script.rpy", 1)
    probe["_PROOF_CANDIDATES"] = (
        [
            probe["_ast_candidate_record"](
                "hero",
                ("smile",),
                "script.rpy",
                2,
                {"stage": 4},
                [],
            )
        ]
        if with_candidate
        else []
    )
    return context, log, scene_lists, calls


def test_script_play_audit_is_default_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    show = _node(Show, line=2, imspec=(("hero", "smile"), [], None))
    probe = load_probe(monkeypatch, [_python_node("stage = 4", line=1), show])
    context, log, _scene_lists, calls = _install_script_play_audit_fixture(probe)
    probe["_SCRIPT_PLAY_AUDIT"] = False

    probe["_script_play_audit"]()

    assert calls == []
    assert log.calls == []
    assert probe["_USAGES"] == []
    assert probe["_DIAGNOSTICS"] == []
    assert probe["_SCRIPT_PLAY_STATEMENTS"] == 0
    assert probe["renpy"].store.stage == 0
    assert context.init_phase is True


def test_script_play_audit_is_diagnostic_only_and_isolated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    show = _node(Show, line=2, imspec=(("hero", "smile"), [], None))
    probe = load_probe(monkeypatch, [_python_node("stage = 4", line=1), show])
    context, log, scene_lists, calls = _install_script_play_audit_fixture(probe)
    original_entries = list(scene_lists.layers["master"])

    probe["_script_play_audit"]()

    store = probe["renpy"].store
    assert store.stage == 0
    assert store.unrelated == 9
    assert context.init_phase is True
    assert context.force_checkpoint is True
    assert log.calls == [True, False]
    assert log.checkpointing_suspended is False
    assert log.current.not_greedy is False
    assert scene_lists.layers["master"] == original_entries
    assert probe["_CURRENT_CANDIDATE_ID"] == "before"
    assert probe["_CURRENT_STATEMENT"] == ("before", "script.rpy", 1)
    assert calls == [("show", "master", ("hero", "smile"))]
    assert probe["_USAGES"] == []
    assert probe["_DIAGNOSTICS"] == ["script_play_audit_complete:2:1:0"]


def test_script_play_audit_reports_uncovered_states(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    show = _node(Show, line=2, imspec=(("hero", "smile"), [], None))
    probe = load_probe(monkeypatch, [_python_node("stage = 4", line=1), show])
    _install_script_play_audit_fixture(probe, with_candidate=False)

    probe["_script_play_audit"]()

    assert any(
        item.startswith("script_play_audit_missing_candidate:hero:")
        for item in probe["_DIAGNOSTICS"]
    )
    assert "script_play_audit_complete:2:1:1" in probe["_DIAGNOSTICS"]


def test_script_play_audit_honours_the_statement_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    show = _node(Show, line=2, imspec=(("hero", "smile"), [], None))
    probe = load_probe(monkeypatch, [_python_node("stage = 4", line=1), show])
    _install_script_play_audit_fixture(probe)
    probe["_SCRIPT_PLAY_AUDIT_MAX_STATEMENTS"] = 1

    probe["_script_play_audit"]()

    assert "script_play_audit_budget_exceeded:1" in probe["_DIAGNOSTICS"]
    assert "script_play_audit_complete:1:0:0" in probe["_DIAGNOSTICS"]
    assert probe["_SCRIPT_PLAY_STATEMENTS"] == 1
