"""Downstream application model and output verification tests."""

from __future__ import annotations

from pathlib import Path

from converter.composite.apply.matrix import load_application_matrix
from converter.composite.apply.model import SubstitutionRecord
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
