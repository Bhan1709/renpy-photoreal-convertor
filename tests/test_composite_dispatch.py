"""Definition-level dispatch emission tests."""

from __future__ import annotations

import json
import os
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from converter.composite.apply.dispatch import (
    DispatchState,
    emit_definition_dispatch,
    load_definition_states,
    state_image_name,
)
from converter.composite.storage import connect, create_run


def _database(tmp_path: Path, *, lifecycle: str = "complete"):
    conn = connect(tmp_path / "dispatch.sqlite")
    create_run(conn, provider="test", run_id="run")
    conn.execute("UPDATE runs SET lifecycle = ? WHERE run_id = 'run'", (lifecycle,))
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind, standalone_role, raw_json
        ) VALUES ('def1', 'key1', 'run', 'ha', 'ha', 'layeredimage', 'full-composite', '{}')
        """
    )
    return conn


def _insert_state(
    conn,
    state_id: str,
    outfit: str,
    *,
    status: str = "rendered",
    integrity: str = "valid",
    attributes: tuple[str, ...] = (),
    visual_key: str = "visual",
    render_origin: tuple[int, int] | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO states(
            state_id, definition_id, state_key, visual_key, attrs_json, components_json,
            coverage, integrity, standalone_eligibility, status, output_path, metadata_json
        ) VALUES (?, 'def1', ?, ?, ?, '[]', 'runtime-resolved',
                  ?, 'full-composite', ?, ?, ?)
        """,
        (
            state_id,
            state_id,
            visual_key,
            json.dumps(attributes),
            integrity,
            status,
            f"out/ha{outfit}.webp" if status in ("rendered", "cached") else None,
            json.dumps(
                {
                    "state_tag": f"v_outfit_{outfit}",
                    "symbolic_overrides": {"giXS1EmmaOutfit": outfit},
                    **(
                        {
                            "render_origin": {
                                "x": render_origin[0],
                                "y": render_origin[1],
                            }
                        }
                        if render_origin is not None
                        else {}
                    ),
                }
            ),
        ),
    )


def test_definition_dispatch_maps_exact_states_without_cross_product(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    _insert_state(conn, "s1", "0")
    _insert_state(conn, "s2", "1")

    states = load_definition_states(conn, "def1")
    text = emit_definition_dispatch("ha", states)

    assert len(states) == 2
    assert "def ce_dispatch_" in text
    assert "(st, at):" in text
    assert "str(getattr(renpy.store, 'giXS1EmmaOutfit')) == '0'" in text
    assert "str(getattr(renpy.store, 'giXS1EmmaOutfit')) == '1'" in text
    assert 'return "ce_state_' in text
    assert ", None" in text
    assert "raise Exception" in text
    assert "if True" not in text
    assert text.count("DynamicDisplayable") == 1
    assert "init 1000:\n    image ha = DynamicDisplayable(" in text

    callback_source = text.split("init python:\n", 1)[1].rsplit("\ninit 1000:", 1)[0]
    namespace = {
        "renpy": SimpleNamespace(store=SimpleNamespace(giXS1EmmaOutfit=1))
    }
    exec(textwrap.dedent(callback_source), namespace)  # noqa: S102
    callback = next(value for value in namespace.values() if callable(value))
    assert callback(0, 0) == (state_image_name(states[1]), None)
    namespace["renpy"].store.giXS1EmmaOutfit = 2
    with pytest.raises(Exception, match="Unmapped composite state for ha"):
        callback(0, 0)


def test_definition_states_dedupe_identical_outputs_across_visual_ids(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    _insert_state(conn, "s1", "0", visual_key="raw")
    _insert_state(conn, "s2", "0", visual_key="witness")
    conn.execute(
        """
        INSERT INTO states(
            state_id, definition_id, state_key, visual_key, attrs_json, components_json,
            coverage, integrity, standalone_eligibility, status, output_path, metadata_json
        ) VALUES ('empty', 'def1', 'empty', 'empty', '[]', '[]', 'runtime-resolved',
                  'valid', 'full-composite', 'pending', NULL,
                  '{"symbolic_overrides":{"outfit":"9"}}')
        """
    )

    states = load_definition_states(conn, "def1")
    assert [state.state_id for state in states] == ["s1"]


def test_definition_dispatch_canonicalizes_output_path_aliases(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    _insert_state(conn, "s1", "0", visual_key="raw")
    _insert_state(conn, "s2", "0", visual_key="legacy-visual")
    conn.execute(
        "UPDATE states SET output_path = ? WHERE state_id = 's2'",
        ("out\\ha0.webp",),
    )

    states = load_definition_states(conn, "def1")
    assert len(states) == 1
    text = emit_definition_dispatch("ha", states)
    assert text.count("str(getattr(renpy.store, 'giXS1EmmaOutfit')) == '0'") == 1

    other_origin = DispatchState(
        "other",
        "out/ha0.webp",
        {"giXS1EmmaOutfit": "0"},
        origin_x=1,
    )
    with pytest.raises(ValueError, match="duplicate dispatch condition"):
        emit_definition_dispatch("ha", (states[0], other_origin))


def test_definition_states_use_exact_visual_output_aliases(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    _insert_state(conn, "s1", "0")
    _insert_state(conn, "s2", "1", status="pending", integrity="valid")
    states = load_definition_states(conn, "def1")
    assert len(states) == 2
    assert states[0].output_path == states[1].output_path
    assert states[1].output_state_id == "s1"
    assert states[0].overrides != states[1].overrides
    text = emit_definition_dispatch("ha", states)
    assert "giXS1EmmaOutfit" in text


def test_definition_dispatch_restores_negative_origin_and_alias_geometry(
    tmp_path: Path,
) -> None:
    conn = _database(tmp_path)
    _insert_state(conn, "s1", "0", render_origin=(-3, -2))
    _insert_state(conn, "s2", "1", status="pending", integrity="valid")

    states = load_definition_states(conn, "def1")
    assert [(state.origin_x, state.origin_y) for state in states] == [
        (-3, -2),
        (-3, -2),
    ]
    text = emit_definition_dispatch("ha", states)
    assert text.count('Transform("composites/ha0.webp", xoffset=-3, yoffset=-2)') == 2


def test_q1monster_alias_uses_one_atomic_target(tmp_path: Path) -> None:
    from converter.composite.storage.evidence import execution_witness_aliases
    from converter.composite.storage.matrix import (
        _dispatch_ineligibility,
        _load_states,
        output_aliases,
    )

    conn = _database(tmp_path)
    _insert_state(
        conn,
        "a-alias",
        "raw",
        status="pending",
        integrity="unresolved",
        visual_key="monster",
    )
    conn.execute(
        "UPDATE states SET coverage = 'unresolved', metadata_json = ? "
        "WHERE state_id = 'a-alias'",
        (
            json.dumps(
                {
                    "state_tag": "unresolved",
                    "assumed_dims": ["q1Monster", "q1Player"],
                    "symbolic_overrides": {},
                    "produced_by": [
                        {"file": "game/q1.rpyc", "line": 100, "label": "q1"}
                    ],
                }
            ),
        ),
    )
    _insert_state(
        conn,
        "b-monster",
        "0",
        visual_key="monster",
        render_origin=(-4, 6),
    )
    monster_provenance = [
        {"file": "game/q1.rpyc", "line": 105, "label": "q1"}
    ]
    conn.execute(
        "UPDATE states SET metadata_json = ? WHERE state_id = 'b-monster'",
        (
            json.dumps(
                {
                    "state_tag": "monster",
                    "symbolic_overrides": {"q1Monster": "1", "q1Player": "0"},
                    "render_origin": {"x": -4, "y": 6},
                    "produced_by": monster_provenance,
                }
            ),
        ),
    )
    _insert_state(conn, "c-player", "1", visual_key="player")
    conn.execute(
        "UPDATE states SET metadata_json = ? WHERE state_id = 'c-player'",
        (
            json.dumps(
                {
                    "state_tag": "player",
                    "symbolic_overrides": {"q1Monster": "1", "q1Player": "1"},
                    "produced_by": [
                        {"file": "game/q1.rpyc", "line": 100, "label": "q1"}
                    ],
                }
            ),
        ),
    )

    # The execution-only witness is the player branch, but the preferred
    # exact-visual output is the monster branch. Mixing them creates a false
    # duplicate q1Player=1 condition with different output paths.
    assert execution_witness_aliases(conn, "def1")["a-alias"] == (
        "out/ha1.webp",
        "c-player",
    )
    assert output_aliases(conn, "def1")["a-alias"] == (
        "out/ha0.webp",
        "b-monster",
    )

    matrix_states = _load_states(conn, "run")["def1"]
    matrix_alias = next(
        state for state in matrix_states if state["row"]["state_id"] == "a-alias"
    )
    assert matrix_alias["row"]["output_path"] == "out/ha0.webp"
    assert matrix_alias["metadata"]["output_alias_state_id"] == "b-monster"
    assert matrix_alias["metadata"]["dispatch_override_alias_state_id"] == "b-monster"
    assert matrix_alias["metadata"]["symbolic_overrides"] == {
        "q1Monster": "1",
        "q1Player": "0",
    }
    assert matrix_alias["metadata"]["render_origin"] == {"x": -4, "y": 6}
    assert matrix_alias["metadata"]["produced_by"] == monster_provenance
    assert _dispatch_ineligibility(matrix_states) is None

    states = load_definition_states(conn, "def1")
    assert len(states) == 2
    aliased = states[0]
    assert aliased.state_id == "a-alias"
    assert aliased.output_state_id == "b-monster"
    assert aliased.output_path == "out/ha0.webp"
    assert aliased.overrides == {"q1Monster": "1", "q1Player": "0"}
    assert (aliased.origin_x, aliased.origin_y) == (-4, 6)
    assert {state.overrides["q1Player"] for state in states} == {"0", "1"}
    emit_definition_dispatch("ha", states)


def test_definition_states_ignore_explicitly_unreachable_states(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    _insert_state(conn, "s1", "0")
    _insert_state(conn, "unreachable", "1", status="pending", integrity="invalid-unreachable")

    states = load_definition_states(conn, "def1")
    assert [state.state_id for state in states] == ["s1"]


def test_definition_dispatch_requires_complete_run_and_frontiers(tmp_path: Path) -> None:
    conn = _database(tmp_path, lifecycle="partial")
    _insert_state(conn, "s1", "0")
    with pytest.raises(ValueError, match="complete exploration run"):
        load_definition_states(conn, "def1")

    conn.execute("UPDATE runs SET lifecycle = 'complete' WHERE run_id = 'run'")
    conn.execute(
        """
        INSERT INTO frontiers(run_id, checkpoint_id, status, reason)
        VALUES ('run', 'checkpoint', 'open', 'unexplored')
        """
    )
    with pytest.raises(ValueError, match="exhausted exploration frontiers"):
        load_definition_states(conn, "def1")


def test_dispatch_accepts_carried_cap_closed_by_target_witnesses(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    _insert_state(conn, "s1", "0")
    conn.execute(
        """
        INSERT INTO frontiers(run_id, checkpoint_id, status, reason)
        VALUES ('run', 'meta:carried_total_cap_exceeded', 'open', 'carried_total_cap_exceeded')
        """
    )
    conn.execute(
        """
        UPDATE runs SET metrics_json = json_set(
            metrics_json,
            '$.coverage.carried_cap_targets',
            json('[{"target":"journalPhotoView"}]')
        ) WHERE run_id = 'run'
        """
    )
    conn.execute(
        """
        INSERT INTO frontiers(run_id, checkpoint_id, status, reason)
        VALUES ('run', 'target:journalPhotoView', 'exhausted', 'target witness exhausted')
        """
    )

    states = load_definition_states(conn, "def1")
    assert [state.state_id for state in states] == ["s1"]


def test_definition_dispatch_rejects_unrendered_states(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    _insert_state(conn, "s1", "0")
    _insert_state(conn, "s2", "1", status="pending", integrity="unknown")
    with pytest.raises(ValueError, match="not a valid rendered dispatch output"):
        load_definition_states(conn, "def1")


def test_definition_states_preserve_combined_attributes_and_variables(tmp_path: Path) -> None:
    conn = _database(tmp_path)
    _insert_state(conn, "s1", "0", attributes=("hb1",))
    states = load_definition_states(conn, "def1")
    assert states[0].attributes == ("hb1",)
    assert states[0].overrides == {"giXS1EmmaOutfit": "0"}


def test_definition_dispatch_rejects_catchall_duplicate_and_mixed_dimensions() -> None:
    with pytest.raises(ValueError, match="no valid rendered states"):
        emit_definition_dispatch("empty", ())

    state = DispatchState(state_id="s1", output_path="out/a.webp")
    with pytest.raises(ValueError, match="catch-all default is forbidden"):
        emit_definition_dispatch("ha", (state,))

    grounded = DispatchState("s2", "out/b.webp", {"outfit": "1"})
    with pytest.raises(ValueError, match="inconsistent symbolic dimensions"):
        emit_definition_dispatch("ha", (grounded, DispatchState("s3", "out/c.webp", {"hair": "1"})))
    with pytest.raises(ValueError, match="duplicate dispatch condition"):
        emit_definition_dispatch(
            "ha",
            (grounded, DispatchState("s4", "out/d.webp", {"outfit": "1"})),
        )


def test_state_image_name_is_stable() -> None:
    state = DispatchState(state_id="s1", output_path="out/a.webp")
    assert state_image_name(state) == state_image_name(state)
    assert state_image_name(state).startswith("ce_state_")


@pytest.mark.skipif(
    os.environ.get("RUN_ENGINE_SMOKE") != "1",
    reason="engine-backed dispatch compilation; set RUN_ENGINE_SMOKE=1 to run",
)
def test_priority_definition_dispatch_compiles_with_real_renpy(tmp_path: Path) -> None:
    from converter.composite.apply.verify import compile_renpy_project
    from converter.composite.config import load_composite_config

    config = load_composite_config()
    assert config.runtime_executable is not None
    game = tmp_path / "game"
    game.mkdir()
    states = (
        DispatchState(
            "s0", "out/ha0.webp", {"outfit": "0"}, origin_x=-3, origin_y=-2
        ),
        DispatchState("s1", "out/ha1.webp", {"outfit": "1"}),
    )
    generated = emit_definition_dispatch("ha", states)
    (game / "dispatch_test.rpy").write_text(
        'image ha = "old.png"\n' + generated + "\nlabel start:\n    show ha\n",
        encoding="utf-8",
    )
    result = compile_renpy_project(
        tmp_path,
        runtime_python=config.runtime_executable,
        launcher=config.runtime_base / config.launcher_name,
        runtime_base=config.runtime_base,
    )
    assert result.returncode == 0, result.output
