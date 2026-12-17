"""Downstream application model and output verification tests."""

from __future__ import annotations

from pathlib import Path

from converter.composite.apply.matrix import load_application_matrix
from converter.composite.apply.model import SubstitutionRecord
from converter.composite.apply.renpy_emit import (
    emit_direct_site,
    emit_image_definition,
    emit_site_statement,
    image_name,
    output_relpath,
)
from converter.composite.apply.rewrite import rewrite_file, rewrite_source
from converter.composite.apply.verify import (
    missing_outputs,
    records_for_definition,
    verify_application_matrix,
)
from converter.composite.storage import (
    connect,
    create_run,
    ingest_composites_manifest,
    ingest_shard,
)


def _new_db(tmp_path: Path):
    conn = connect(tmp_path / "apply.sqlite")
    create_run(conn, provider="test", run_id="run")
    return conn


def _write_shard(path: Path, records: list[dict]) -> Path:
    path.write_text(
        "\n".join(__import__("json").dumps(record) for record in records) + "\n",
        encoding="utf-8",
    )
    return path


def _sample_records() -> list[dict]:
    return [
        {"type": "meta", "partial": False},
        {
            "type": "image_def",
            "name": "ha",
            "tag": "ha",
            "kind": "layeredimage",
            "components": [],
            "states": [
                {
                    "attrs": ["hb1"],
                    "state_tag": "hb1",
                    "coverage": "runtime-resolved",
                    "integrity": "valid",
                    "renderable": True,
                    "status": "rendered",
                    "output_path": "out/ha__hb1.webp",
                    "produced_by": [{"file": "game/a.rpyc", "line": 10, "label": "start"}],
                    "components": [{"source": "a/body.png", "kind": "file"}],
                }
            ],
        },
        {
            "type": "usage",
            "statement": "show",
            "name": "ha hb1",
            "tag": "ha",
            "source_file": "game/a.rpy",
            "line": 10,
            "label": "start",
            "attributes": ["hb1"],
            "cumulative_attrs": ["hb1", "he1"],
        },
        {"type": "character", "variable": "h", "name": "Hazel", "image_tag": "ha"},
    ]


def _manifest_for_valid_sample() -> dict:
    return {
        "schema": 2,
        "composites": [
            {
                "name": "ha",
                "tag": "ha",
                "kind": "layeredimage",
                "metadata": {"renderable": True},
                "states": [
                    {
                        "suffix": "__hb1",
                        "state": {
                            "coverage": "runtime-resolved",
                            "attrs": ["hb1"],
                            "state_tag": "hb1",
                            "produced_by": [{"file": "game/a.rpyc", "line": 10, "label": "start"}],
                        },
                        "status": "rendered",
                        "output_path": "out/ha__hb1.webp",
                    }
                ],
            }
        ],
    }


def _record(**overrides) -> SubstitutionRecord:
    payload = {
        "usage_id": "u1",
        "definition_id": "d1",
        "state_id": "s1",
        "source_file": "game/a.rpy",
        "source_line": 10,
        "label": "start",
        "statement": "show",
        "raw_name": "ha hb1",
        "attributes": ["hb1"],
        "cumulative_attrs": ["hb1", "he1"],
        "status": "covered",
        "strategy": "site-image",
        "output_path": "out/ha.webp",
        "reason": {},
    }
    payload.update(overrides)
    return SubstitutionRecord.from_json(payload)


def test_typed_record_requires_outputs_only_for_visual_strategies() -> None:
    assert _record().apply_eligible
    assert _record(output_path=None).apply_eligible is False
    assert _record(status="non-visual-noop", output_path=None).apply_eligible
    assert _record(status="gui-filtered", output_path=None).apply_eligible
    assert not _record(status="invalid-incomplete").apply_eligible


def test_application_matrix_is_not_ready_when_outputs_are_missing(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    records = [record for record in records if record["type"] != "error"]
    shard = _write_shard(tmp_path / "apply.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest_path = tmp_path / "composites.json"
    manifest_path.write_text(__import__("json").dumps(_manifest_for_valid_sample()), encoding="utf-8")
    ingest_composites_manifest(conn, "run", manifest_path)

    matrix = load_application_matrix(conn, "run")
    assert matrix.records[0].status == "covered"
    assert matrix.apply_ready is False  # run lifecycle remains running
    assert verify_application_matrix(matrix, root=tmp_path / "missing") == (
        "missing output for usage: " + matrix.records[0].usage_id,
    )
    output = tmp_path / "out" / "ha__hb1.webp"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"fake")
    assert missing_outputs(matrix, root=tmp_path) == ()
    assert records_for_definition(matrix, matrix.records[0].definition_id)[0].state_id is not None


def test_application_matrix_preserves_selected_state_origin(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"] = records[1]["states"][:1]
    shard = _write_shard(tmp_path / "origin.ndjson", records)
    assert ingest_shard(conn, "run", shard).complete
    manifest = _manifest_for_valid_sample()
    manifest["composites"][0]["states"][0]["state"]["render_origin"] = {
        "x": -5,
        "y": -2,
    }
    manifest_path = tmp_path / "origin-composites.json"
    manifest_path.write_text(__import__("json").dumps(manifest), encoding="utf-8")
    ingest_composites_manifest(conn, "run", manifest_path)

    matrix = load_application_matrix(conn, "run")
    assert matrix.records[0].render_origin == (-5, -2)
    assert "xoffset=-5, yoffset=-2" in emit_image_definition(matrix.records[0])


def test_application_matrix_uses_compact_reason_view(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records = _sample_records()
    records[1]["states"][0]["attrs"] = []
    records[1]["states"][0]["symbolic_overrides"] = {"outfit": "1"}
    records[2]["line"] = 999
    records[2]["source_file"] = "game/other.rpy"
    records[2]["label"] = "other"
    records[2]["name"] = "ha"
    records[2]["attributes"] = []
    records[2]["cumulative_attrs"] = []
    assert ingest_shard(conn, "run", _write_shard(tmp_path / "compact.ndjson", records)).complete
    manifest = _manifest_for_valid_sample()
    manifest_state = manifest["composites"][0]["states"][0]["state"]
    manifest_state["attrs"] = []
    manifest_state["symbolic_overrides"] = {"outfit": "1"}
    manifest_path = tmp_path / "compact-composites.json"
    manifest_path.write_text(__import__("json").dumps(manifest), encoding="utf-8")
    ingest_composites_manifest(conn, "run", manifest_path)

    matrix = load_application_matrix(conn, "run")
    assert matrix.records[0].status == "definition-dispatch"
    assert matrix.records[0].reason["reason"]
    assert "dispatch_state_ids" not in matrix.records[0].reason
    assert conn.execute("SELECT COUNT(*) FROM definition_dispatch_states").fetchone()[0] == 1


def test_direct_emitter_preserves_placement_transition_and_image_identity(tmp_path: Path) -> None:
    record = _record(
        layer="master",
        zorder=4.0,
        behind=("bgLake", "bgHome"),
        at_list=("slowdissolve",),
        transition_expr="fade",
        output_path="D:/game/composites/Sam/gh.webp",
    )
    assert image_name(record).startswith("ce_")
    assert output_relpath(record) == "composites/Sam/gh.webp"
    assert emit_image_definition(record) == (
        f'image {image_name(record)} = "composites/Sam/gh.webp"'
    )
    assert emit_site_statement(record) == (
        f"show {image_name(record)} onlayer master zorder 4.0 "
        "behind bgLake, bgHome at slowdissolve with fade"
    )
    assert emit_direct_site(record).startswith("image ce_")


def test_direct_emitter_restores_negative_render_origin() -> None:
    record = _record(
        output_path="D:/game/composites/Sam/shifted.webp",
        reason={"render_origin": {"x": -7, "y": -5}},
    )
    assert record.render_origin == (-7, -5)
    assert emit_image_definition(record) == (
        f'image {image_name(record)} = Transform('
        '"composites/Sam/shifted.webp", xoffset=-7, yoffset=-5)'
    )


def test_direct_rewrite_rejects_conflicting_variants_at_one_line() -> None:
    source = "label start:\n    show ha hb1\n"
    records = [
        _record(source_line=2, output_path="out/first.webp"),
        _record(source_line=2, output_path="out/second.webp"),
    ]
    result = rewrite_source(source, records)
    assert result.edits == ()
    assert result.source == source
    assert any("require definition dispatch" in reason for reason in result.blocked)


def test_direct_rewrite_is_idempotent_and_preserves_other_statements(tmp_path: Path) -> None:
    source = (
        "label start:\n"
        "    show ha hb1\n"
        "    show ha other\n"
        "    call screen interactUI\n"
    )
    record = _record(source_file="game/a.rpy", source_line=2)
    result = rewrite_source(source, [record])
    assert len(result.edits) == 1
    assert result.blocked == ()
    assert result.source.count("show ce_") == 1
    assert "show ha other" in result.source
    assert "call screen interactUI" in result.source
    assert result.source_hash_before != result.source_hash_after

    second = rewrite_source(result.source, [record])
    assert second.edits == ()
    assert second.blocked == ()
    assert second.source.count("show ce_") == 1


def test_direct_rewrite_preserves_child_transform_block(tmp_path: Path) -> None:
    source = (
        "label start:\n"
        "    show ha:\n"
        "        zoom 0.5\n"
    )
    record = _record(source_file="game/a.rpy", source_line=2)
    result = rewrite_source(source, [record])
    assert result.blocked == ()
    lines = result.source.splitlines()
    assert lines[2].startswith("    show ce_")
    assert lines[2].endswith(":")
    assert lines[3] == "        zoom 0.5"


def test_rewrite_file_is_atomic_and_keeps_backup(tmp_path: Path) -> None:
    path = tmp_path / "a.rpy"
    original = "label start:\n    show ha hb1\n"
    path.write_text(original, encoding="utf-8")
    result = rewrite_file(path, [_record(source_file="a.rpy", source_line=2)], write=True)
    assert path.read_text(encoding="utf-8") == result.source
    assert path.with_name("a.rpy.bak").read_text(encoding="utf-8") == original
    assert not path.with_name("a.rpy.tmp").exists()


def test_v1_database_is_migrated_with_usage_output_links(tmp_path: Path) -> None:
    conn = __import__("sqlite3").connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE definition_usages (
            usage_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            definition_id TEXT,
            site_id TEXT NOT NULL,
            raw_name TEXT,
            attributes_json TEXT NOT NULL DEFAULT '[]',
            cumulative_attrs_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL,
            strategy TEXT,
            reason_json TEXT NOT NULL DEFAULT '{}'
        );
        PRAGMA user_version = 1;
        """
    )
    from converter.composite.storage import initialize_schema

    initialize_schema(conn)
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(definition_usages)").fetchall()
    }
    assert "state_id" in columns
    assert "output_path" in columns
    assert "layer" in columns
    assert "zorder" in columns
    assert "behind_json" in columns
    assert "at_list_json" in columns
    assert "dynamic_expression" in columns
    assert "transition_expr" in columns
    tables = {
        row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert "application_reports" in tables
    assert "application_source_results" in tables
    assert "application_generated_sources" in tables
    assert "scene_members" in tables
    tables = {
        row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert "definition_dispatch_states" in tables
    assert "state_output_aliases" in tables
    assert "usage_state_evidence" in tables
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 6
