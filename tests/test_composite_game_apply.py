"""Multi-file SQLite-to-Ren'Py application tests."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from converter.composite.apply.game import apply_to_game
from converter.composite.storage import connect, create_run


def _fixture(
    tmp_path: Path,
    *,
    statement: str = "show",
    same_site: bool = True,
    symbolic_overrides: dict[str, str] | None = None,
    attributes: tuple[str, ...] = (),
) -> tuple[sqlite3.Connection, Path, Path]:
    game = tmp_path / "game"
    game.mkdir()
    composites = game / "composites"
    composites.mkdir()
    output = composites / "out.webp"
    output.write_bytes(b"image")
    screen = statement == "show_screen"
    name = "inventory" if screen else "ha"
    if screen:
        original = (
            "screen inventory:\n"
            '    add "old.png"\n'
            '    key "game_menu" action Return("done")\n'
            "label start:\n"
            "    call screen inventory\n"
        )
        line = 5
    elif statement == "say":
        original = 'label start:\n    y hb1 "Hello"\n'
        line = 2
    else:
        original = "label start:\n    show ha\n"
        line = 2
    source = game / "a.rpy"
    source.write_text(original, encoding="utf-8")

    conn = connect(tmp_path / "run.sqlite")
    create_run(conn, provider="test", run_id="run")
    conn.execute("UPDATE runs SET lifecycle = 'complete' WHERE run_id = 'run'")
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind, standalone_role, raw_json
        ) VALUES ('def1', 'key1', 'run', ?, ?, ?, 'full-composite', '{}')
        """,
        (name, name, "screen" if screen else "layeredimage"),
    )
    produced_by = (
        [{"file": "game/a.rpyc", "line": line, "label": "start"}] if same_site else []
    )
    conn.execute(
        """
        INSERT INTO states(
            state_id, definition_id, state_key, visual_key, attrs_json, components_json,
            coverage, integrity, standalone_eligibility, status, output_path, metadata_json
        ) VALUES ('s1', 'def1', 's1', 'visual', ?, '[]', 'runtime-resolved',
                  'valid', 'full-composite', 'rendered', ?, ?)
        """,
        (
            json.dumps(attributes),
            str(output),
            json.dumps(
                {
                    "produced_by": produced_by,
                    "symbolic_overrides": symbolic_overrides or {},
                }
            ),
        ),
    )
    conn.execute(
        """
        INSERT INTO sites(site_id, source_file, source_line, label, statement)
        VALUES ('site1', 'game/a.rpy', ?, 'start', ?)
        """,
        (line, statement),
    )
    conn.execute(
        """
        INSERT INTO definition_usages(
            usage_id, run_id, definition_id, site_id, raw_name, attributes_json, status
        ) VALUES ('u1', 'run', 'def1', 'site1', ?, ?, 'pending')
        """,
        (name, json.dumps(attributes)),
    )
    return conn, game, source


def test_unsafe_screen_extraction_is_retained_natively(tmp_path: Path) -> None:
    conn, game, source = _fixture(tmp_path, statement="show_screen")
    source.write_text(
        "screen inventory:\n"
        "    hbox:\n"
        '        add "old.png"\n'
        '    key "game_menu" action Return("done")\n'
        "label start:\n"
        "    call screen inventory\n",
        encoding="utf-8",
    )
    original = source.read_text(encoding="utf-8")

    result = apply_to_game(conn, "run", game)
    assert result.apply_ready, result.blockers
    assert result.sources == ()
    assert source.read_text(encoding="utf-8") == original
    assert any("scene-group" in item for item in result.unchanged)
    assert len(result.output_resolution) == 1
    assert result.output_resolution[0].resolution == "native-layout"
    assert result.output_resolution[0].coverage_gap is False
    report = conn.execute(
        "SELECT blockers_json FROM application_reports WHERE application_id = ?",
        (result.report_id,),
    ).fetchone()
    assert json.loads(report[0]) == []


def test_conflicting_global_attribute_dispatch_is_retained_natively(tmp_path: Path) -> None:
    conn, game, _source = _fixture(
        tmp_path, same_site=False, attributes=("hb1",), symbolic_overrides={"giXS1EmmaOutfit": "0"}
    )
    conn.execute(
        """
        UPDATE states SET metadata_json = '{"produced_by":[{"file":"game/a.rpyc","line":200}],"symbolic_overrides":{"giXS1EmmaOutfit":"0"}}'
        WHERE state_id = 's1'
        """
    )
    conn.execute(
        """
        INSERT INTO states(
            state_id, definition_id, state_key, visual_key, attrs_json, components_json,
            coverage, integrity, standalone_eligibility, status, output_path, metadata_json
        ) VALUES ('s2', 'def1', 's2', 'visual2', '["hb1"]', '[]', 'runtime-resolved',
                  'valid', 'full-composite', 'rendered', ?, '{"produced_by":[{"file":"game/a.rpyc","line":100}],"symbolic_overrides":{"giXS1EmmaOutfit":"0"}}')
        """,
        (str(game / "composites" / "out2.webp"),),
    )
    conn.execute(
        """
        INSERT INTO sites(site_id, source_file, source_line, label, statement)
        VALUES ('site2', 'game/a.rpy', 100, 'other', 'show')
        """
    )
    (game / "composites" / "out2.webp").write_bytes(b"image")

    result = apply_to_game(conn, "run", game)
    assert result.apply_ready, result.blockers
    assert result.generated == ()
    assert any("scene-group" in item for item in result.unchanged)
    assert not any("duplicate" in blocker for blocker in result.blockers)
    assert {item.resolution for item in result.output_resolution} == {
        "native-conflict"
    }
    assert not any(item.coverage_gap for item in result.output_resolution)


def test_multi_file_direct_application_is_atomic_and_idempotent(tmp_path: Path) -> None:
    conn, game, source = _fixture(tmp_path)
    original = source.read_text(encoding="utf-8")

    planned = apply_to_game(conn, "run", game)
    assert planned.apply_ready, planned.blockers
    assert not planned.written
    assert source.read_text(encoding="utf-8") == original
    assert "show ce_" in planned.sources[0].result.source

    replanned = apply_to_game(conn, "run", game)
    assert replanned.report_id == planned.report_id
    assert conn.execute("SELECT COUNT(*) FROM application_reports").fetchone()[0] == 1
    report = conn.execute(
        "SELECT apply_ready, written FROM application_reports WHERE application_id = ?",
        (planned.report_id,),
    ).fetchone()
    assert tuple(report) == (1, 0)
    source_report = conn.execute(
        "SELECT edits_json FROM application_source_results WHERE application_id = ?",
        (planned.report_id,),
    ).fetchone()
    assert "show ce_" in source_report[0]
    assert [item.resolution for item in planned.output_resolution] == ["emitted"]
    matrix_report = json.loads(
        conn.execute(
            "SELECT matrix_json FROM application_reports WHERE application_id = ?",
            (planned.report_id,),
        ).fetchone()[0]
    )
    assert matrix_report["output_closure"]["coverage_gaps"] == 0
    assert matrix_report["output_closure"]["referenced"] == 1

    applied = apply_to_game(conn, "run", game, write=True)
    assert applied.apply_ready, applied.blockers
    assert applied.written
    assert "show ce_" in source.read_text(encoding="utf-8")
    assert source.with_name("a.rpy.bak").read_text(encoding="utf-8") == original

    repeated = apply_to_game(conn, "run", game, write=True)
    assert repeated.apply_ready, repeated.blockers
    assert all(
        item.result.source_hash_before == item.result.source_hash_after
        for item in repeated.sources
    )


def test_output_ledger_marks_unexplained_unreferenced_output_as_gap(tmp_path: Path) -> None:
    from converter.composite.apply.closure import build_output_resolution

    conn, game, _source = _fixture(tmp_path)
    planned = apply_to_game(conn, "run", game)
    resolution = build_output_resolution(
        conn, "run", game, planned.matrix.records, []
    )
    assert len(resolution) == 1
    assert resolution[0].resolution == "application-gap"
    assert resolution[0].coverage_gap is True


def test_multi_file_definition_dispatch_uses_generated_source(tmp_path: Path) -> None:
    conn, game, source = _fixture(
        tmp_path,
        same_site=False,
        symbolic_overrides={"outfit": "0"},
    )
    original = source.read_text(encoding="utf-8")

    planned = apply_to_game(conn, "run", game)
    assert planned.apply_ready, planned.blockers
    assert len(planned.generated) == 1
    generated = planned.generated[0]
    assert generated.path.name.startswith("zzzz_ce_")
    assert "init 1000:\n    image ha = DynamicDisplayable(" in generated.content
    assert planned.sources == ()

    applied = apply_to_game(conn, "run", game, write=True)
    assert applied.written
    assert source.read_text(encoding="utf-8") == original
    assert generated.path.read_text(encoding="utf-8") == generated.content
    stored = conn.execute(
        "SELECT content FROM application_generated_sources WHERE application_id = ?",
        (applied.report_id,),
    ).fetchone()
    assert stored[0] == generated.content


def test_multi_file_static_attributes_use_guarded_dispatch(tmp_path: Path) -> None:
    conn, game, _source = _fixture(
        tmp_path,
        same_site=False,
        attributes=("yb1", "yb1"),
    )
    planned = apply_to_game(conn, "run", game)
    assert planned.apply_ready, planned.blockers
    assert len(planned.generated) == 1
    content = planned.generated[0].content
    assert "image ha yb1" in content
    assert "renpy.config.adjust_attributes['ha']" in content
    assert "_ce_unmapped" in content


def test_multi_file_combined_states_use_attribute_dispatch(tmp_path: Path) -> None:
    conn, game, _source = _fixture(
        tmp_path,
        same_site=False,
        symbolic_overrides={"outfit": "1"},
        attributes=("yb1",),
    )
    planned = apply_to_game(conn, "run", game)
    assert planned.apply_ready, planned.blockers
    assert len(planned.generated) == 1
    content = planned.generated[0].content
    assert "image ha yb1 = DynamicDisplayable(" in content
    assert "str(getattr(renpy.store, 'outfit')) == '1'" in content


def test_say_with_attributes_keeps_dialogue_source_unchanged(tmp_path: Path) -> None:
    conn, game, source = _fixture(
        tmp_path,
        statement="say",
        attributes=("hb1",),
    )
    original = source.read_text(encoding="utf-8")
    planned = apply_to_game(conn, "run", game)
    assert planned.apply_ready, planned.blockers
    assert len(planned.generated) == 1
    assert "image ha hb1" in planned.generated[0].content
    assert planned.sources == ()
    assert source.read_text(encoding="utf-8") == original


def test_native_animation_is_unchanged_by_application(tmp_path: Path) -> None:
    conn, game, _source = _fixture(tmp_path)
    output = game / "composites" / "out.webp"
    metadata = {
        "animation": {
            "full_animation_exported": False,
            "full_static_scene": False,
            "role": "scene-overlay",
            "frames": [str(output)],
            "representative_frame": str(output),
        },
        "standalone": {"standalone": True, "role": "scene-overlay"},
    }
    conn.execute(
        "UPDATE definitions SET metadata_json = ? WHERE definition_id = 'def1'",
        (json.dumps(metadata),),
    )
    result = apply_to_game(conn, "run", game)
    assert result.apply_ready, result.blockers
    assert result.unchanged == ("u1: scene-group",)
    assert result.sources == ()


def test_multi_file_screen_application_keeps_call_site(tmp_path: Path) -> None:
    conn, game, _source = _fixture(tmp_path, statement="show_screen")
    planned = apply_to_game(conn, "run", game)
    assert planned.apply_ready, planned.blockers
    final_source = planned.sources[-1].result.source
    assert "screen ce_inventory_interactions:" in final_source
    assert "    call screen inventory\n" in final_source
    assert 'key "game_menu" action Return("done")' in final_source
    assert 'add "old.png"' not in final_source


def test_zero_usage_nested_control_gets_screen_local_hover_dispatch(tmp_path: Path) -> None:
    conn, game, source = _fixture(tmp_path, statement="show_screen")
    source.write_text(
        "screen inventory:\n"
        '    add "old.png"\n'
        "    drag:\n"
        '        child "itemGraphic"\n'
        "        draggable True\n"
        '        hovered SetVariable("active", True)\n'
        '        unhovered SetVariable("active", False)\n'
        '    key "game_menu" action Return("done")\n'
        "label start:\n"
        "    call screen inventory\n",
        encoding="utf-8",
    )
    conn.execute(
        "UPDATE definitions SET metadata_json = ? WHERE definition_id = 'def1'",
        (json.dumps({"control_assets": ["itemGraphic"], "uses_images": ["itemGraphic"]}),),
    )
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind,
            standalone_role, metadata_json, raw_json
        ) VALUES ('child', 'child-key', 'run', 'itemGraphic', 'itemGraphic',
                  'layeredimage', 'full-composite', ?, '{}')
        """,
        (json.dumps({"part_of": ["inventory"]}),),
    )
    for state_id, active, visual in (("idle", "False", "idle-visual"), ("hover", "True", "hover-visual")):
        output = game / "composites" / f"{state_id}.webp"
        output.write_bytes(b"image")
        conn.execute(
            """
            INSERT INTO states(
                state_id, definition_id, state_key, visual_key, attrs_json,
                components_json, coverage, integrity, standalone_eligibility,
                status, output_path, metadata_json
            ) VALUES (?, 'child', ?, ?, '[]', '[{"source":"chars/item.png","kind":"file"}]',
                      'runtime-resolved', 'valid', 'full-composite', 'rendered', ?, ?)
            """,
            (
                state_id,
                state_id,
                visual,
                str(output),
                json.dumps({"symbolic_overrides": {"active": active}}),
            ),
        )

    planned = apply_to_game(conn, "run", game)

    assert planned.apply_ready, planned.blockers
    final_source = planned.sources[-1].result.source
    assert "child DynamicDisplayable(ce_nested_" in final_source
    assert "str(ce_values.get('active')) == 'False'" in final_source
    assert "str(ce_values.get('active')) == 'True'" in final_source
    assert "return 'itemGraphic', None" in final_source
    assert "draggable True" in final_source
    assert 'hovered SetVariable("active", True)' in final_source
    assert conn.execute("SELECT COUNT(*) FROM definition_usages").fetchone()[0] == 1
    assert source.read_text(encoding="utf-8").startswith("screen inventory:")


def test_interaction_only_screen_is_native_without_placeholder_output(tmp_path: Path) -> None:
    conn, game, _source = _fixture(tmp_path, statement="show_screen")
    conn.execute(
        "UPDATE definitions SET metadata_json = ? WHERE definition_id = 'def1'",
        (json.dumps({"interaction_only": True}),),
    )
    conn.execute(
        """
        UPDATE states SET status = 'skipped', output_path = NULL,
            components_json = '[]', metadata_json = ?
        WHERE state_id = 's1'
        """,
        (json.dumps({"interaction_only": True, "symbolic_overrides": {"tab": "1"}}),),
    )

    planned = apply_to_game(conn, "run", game)

    assert planned.apply_ready, planned.blockers
    assert planned.sources == ()
    assert "u1: scene-group" in planned.unchanged
    assert not list(game.glob("zzzz_ce_*.rpy"))


def test_missing_target_output_refuses_every_write(tmp_path: Path) -> None:
    conn, game, source = _fixture(tmp_path)
    original = source.read_text(encoding="utf-8")
    (game / "composites" / "out.webp").unlink()

    result = apply_to_game(conn, "run", game, write=True)
    assert not result.apply_ready
    assert not result.written
    assert any("missing target output" in blocker for blocker in result.blockers)
    assert source.read_text(encoding="utf-8") == original
    assert not source.with_name("a.rpy.bak").exists()
    report = conn.execute(
        "SELECT written, blockers_json FROM application_reports WHERE application_id = ?",
        (result.report_id,),
    ).fetchone()
    assert report[0] == 0
    assert "missing target output" in report[1]


def test_stale_source_hash_refuses_every_write(tmp_path: Path) -> None:
    conn, game, source = _fixture(tmp_path)
    original = source.read_text(encoding="utf-8")
    conn.execute("UPDATE sites SET source_hash = 'outdated' WHERE site_id = 'site1'")

    result = apply_to_game(conn, "run", game, write=True)
    assert not result.apply_ready
    assert not result.written
    assert any("stale source hash" in blocker for blocker in result.blockers)
    assert source.read_text(encoding="utf-8") == original
    assert not source.with_name("a.rpy.bak").exists()
