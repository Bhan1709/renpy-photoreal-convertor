"""SQLite run-store lifecycle and resumable NDJSON ingestion tests."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from converter.composite.storage import (
    SCHEMA_VERSION,
    connect,
    create_run,
    database_checks,
    finalize_run,
    ingest_shard,
    transaction,
    write_run_export,
)
from converter.composite.storage.cli import app as storage_app


def _new_db(tmp_path: Path, name: str = "run.sqlite") -> sqlite3.Connection:
    conn = connect(tmp_path / name)
    create_run(
        conn,
        provider="test",
        run_id="run",
        model_hash="model",
        hook_hash="hook",
    )
    return conn


def _write_shard(path: Path, records: list[dict]) -> Path:
    path.write_text(
        "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return path


def _sample_records() -> list[dict]:
    return [
        {
            "type": "meta",
            "hook_version": "test",
            "renpy_version": "Ren'Py 8.3.2",
            "partial": False,
            "coverage": {"carried_total_cap_exceeded": False},
        },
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
                    "witness_id": "wit1",
                    "produced_by": [
                        {"file": "game/a.rpyc", "line": 10, "label": "start", "statement": "show"}
                    ],
                    "components": [
                        {"source": "a/body.png", "kind": "file", "zorder": 0},
                        {"source": "a/head1.png", "kind": "file", "zorder": 1},
                    ],
                },
                {
                    "attrs": [],
                    "state_tag": "default",
                    "coverage": "runtime-resolved",
                    "renderable": False,
                    "produced_by": [
                        {"file": "game/a.rpyc", "line": 20, "label": "start", "statement": "show"}
                    ],
                    "components": [{"source": "a/body.png", "kind": "file", "zorder": 0}],
                },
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
        {
            "type": "character",
            "variable": "h",
            "name": "Hazel",
            "image_tag": "ha",
        },
        {"type": "error", "where": "screen:test", "error": "benign"},
    ]


def test_schema_initializes_and_seeds_narrator(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == SCHEMA_VERSION
    checks = database_checks(conn)
    assert checks.integrity == "ok"
    assert checks.foreign_key_violations == ()
    narrator = conn.execute(
        "SELECT display_name, is_system FROM characters WHERE character_id = 'narrator'"
    ).fetchone()
    assert narrator["display_name"] == "Narrator"
    assert narrator["is_system"] == 1


def test_ingest_preserves_stable_ordered_visual_keys(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    shard = _write_shard(tmp_path / "shard.ndjson", _sample_records())
    stats = ingest_shard(conn, "run", shard, batch_size=2)

    assert stats.complete
    assert stats.records_read == len(_sample_records())
    assert stats.definitions == 1
    assert stats.states == 2
    assert stats.usages == 1
    assert stats.errors == 1

    states = conn.execute(
        """
        SELECT s.* FROM states s JOIN definitions d ON d.definition_id = s.definition_id
        WHERE d.name = 'ha' ORDER BY s.attrs_json
        """
    ).fetchall()
    assert len(states) == 2
    by_attrs = {row["attrs_json"]: row for row in states}
    assert by_attrs["[]"]["integrity"] == "unresolved"
    assert by_attrs["[]"]["status"] == "pending"
    assert json.loads(by_attrs['["hb1"]']["components_json"]) == [
        {"source": "a/body.png", "kind": "file", "zorder": 0},
        {"source": "a/head1.png", "kind": "file", "zorder": 1},
    ]
    assert by_attrs['["hb1"]']["visual_key"] != by_attrs["[]"]["visual_key"]

    usage = conn.execute("SELECT * FROM definition_usages").fetchone()
    assert usage["definition_id"] is not None
    assert usage["status"] == "pending"
    assert json.loads(usage["cumulative_attrs_json"]) == ["hb1", "he1"]

    source_sites = conn.execute(
        """
        SELECT ss.site_id, st.source_file, st.source_line
        FROM state_sites ss JOIN sites st ON st.site_id = ss.site_id
        ORDER BY st.source_line
        """
    ).fetchall()
    assert [(row["source_file"], row["source_line"]) for row in source_sites] == [
        ("game/a.rpyc", 10),
        ("game/a.rpyc", 20),
    ]


def test_ingest_is_resumable_without_duplicate_rows(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    shard = _write_shard(tmp_path / "shard.ndjson", _sample_records())
    first = ingest_shard(conn, "run", shard, batch_size=1)
    assert first.complete
    before = conn.execute("SELECT COUNT(*) FROM states").fetchone()[0]

    second = ingest_shard(conn, "run", shard, batch_size=1)
    after = conn.execute("SELECT COUNT(*) FROM states").fetchone()[0]

    assert second.already_complete
    assert second.records_read == 0
    assert before == after == 2


def test_changed_shard_cannot_resume_the_same_run(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    shard = _write_shard(tmp_path / "shard.ndjson", _sample_records())
    assert ingest_shard(conn, "run", shard).complete
    changed = _write_shard(tmp_path / "shard.ndjson", _sample_records()[:-1])
    with pytest.raises(ValueError, match="Shard changed"):
        ingest_shard(conn, "run", changed)


def test_invalid_states_cannot_be_marked_rendered(tmp_path: Path) -> None:
    conn = connect(tmp_path / "bad.sqlite")
    info = create_run(conn, provider="test")
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind, standalone_role, raw_json
        ) VALUES ('def1', 'key1', ?, 'ha', 'ha', 'layeredimage', 'full-composite', '{}')
        """,
        (info.run_id,),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO states(
                state_id, definition_id, state_key, visual_key, components_json,
                coverage, integrity, standalone_eligibility, status, metadata_json
            ) VALUES (
                'bad', 'def1', 'key', 'visual', '[]', 'runtime-resolved',
                'invalid-incomplete', 'full-composite', 'rendered', '{}'
            )
            """
        )


def test_part_only_states_cannot_become_rendered(tmp_path: Path) -> None:
    conn = connect(tmp_path / "part.sqlite")
    info = create_run(conn, provider="test")
    conn.execute(
        """
        INSERT INTO definitions(
            definition_id, definition_key, run_id, name, tag, kind, standalone_role, raw_json
        ) VALUES ('def1', 'key1', ?, 'makeup', 'makeup', 'layeredimage', 'part-only', '{}')
        """,
        (info.run_id,),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO states(
                state_id, definition_id, state_key, visual_key, components_json,
                coverage, integrity, standalone_eligibility, status, metadata_json
            ) VALUES (
                'bad', 'def1', 'key', 'visual', '[]', 'runtime-resolved',
                'valid', 'part-only', 'rendered', '{}'
            )
            """
        )


def test_finalize_requires_no_frontier_or_unresolved_state(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    with transaction(conn):
        conn.execute(
            "INSERT INTO frontiers VALUES (?, 'checkpoint', 'open', 'cap', NULL, '{}')", ("run",)
        )
    result = finalize_run(conn, "run")
    assert result.lifecycle == "partial"
    assert result.apply_ready is False
    assert any("frontier" in blocker for blocker in result.blockers)

    with conn:
        conn.execute("DELETE FROM frontiers")
    result = finalize_run(conn, "run")
    assert result.lifecycle == "complete"
    assert result.apply_ready is False  # usage coverage is separate from exploration


def test_finalization_is_atomic_and_preserves_prior_state(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    with transaction(conn):
        conn.execute(
            "INSERT INTO frontiers VALUES (?, 'checkpoint', 'open', 'cap', NULL, '{}')", ("run",)
        )
    finalize_run(conn, "run")
    row = conn.execute("SELECT lifecycle FROM runs WHERE run_id = 'run'").fetchone()
    assert row["lifecycle"] == "partial"
    checks = database_checks(conn)
    assert checks.integrity == "ok"


def test_batched_resume_preserves_definition_and_usage_ordinals(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    records: list[dict] = [{"type": "meta", "partial": False}]
    for index in range(3):
        tag = f"def{index}"
        records.append(
            {
                "type": "image_def",
                "name": tag,
                "tag": tag,
                "kind": "screen",
                "components": [],
                "states": [],
            }
        )
        records.append(
            {
                "type": "usage",
                "statement": "show",
                "name": tag,
                "tag": tag,
                "source_file": f"game/{index}.rpy",
                "line": index + 1,
                "label": "start",
            }
        )
    shard = _write_shard(tmp_path / "multi.ndjson", records)
    stats = ingest_shard(conn, "run", shard, batch_size=1)

    assert stats.definitions == 3
    assert stats.usages == 3
    definition_ids = {
        row["definition_id"] for row in conn.execute("SELECT definition_id FROM definitions")
    }
    assert len(definition_ids) == 3
    usage_ids = {
        row["usage_id"] for row in conn.execute("SELECT usage_id FROM definition_usages")
    }
    assert len(usage_ids) == 3
    assert conn.execute(
        "SELECT COUNT(*) FROM definition_usages WHERE definition_id IS NULL"
    ).fetchone()[0] == 0


def test_debug_export_is_atomic_and_marks_itself_non_authoritative(tmp_path: Path) -> None:
    conn = _new_db(tmp_path)
    shard = _write_shard(tmp_path / "shard.ndjson", _sample_records())
    assert ingest_shard(conn, "run", shard).complete
    export_path = tmp_path / "exports" / "run.json"
    payload = write_run_export(conn, "run", export_path)

    assert payload["authoritative"] is False
    assert payload["counts"]["definitions"] == 1
    assert payload["counts"]["states"] == 2
    assert payload["definitions"][0]["name"] == "ha"
    assert payload["definitions"][0]["usages"][0]["cumulative_attrs_json"] == [
        "hb1",
        "he1",
    ]
    assert export_path.read_text(encoding="utf-8").startswith("{\n  \"authoritative\"")
    assert not (tmp_path / "exports" / "run.json.tmp").exists()


def test_storage_cli_ingests_exports_and_finalizes(tmp_path: Path) -> None:
    shard = _write_shard(tmp_path / "cli.ndjson", _sample_records())
    database = tmp_path / "cli.sqlite"
    export_path = tmp_path / "cli-export.json"
    result = CliRunner().invoke(
        storage_app,
        [
            "--shard",
            str(shard),
            "--database",
            str(database),
            "--run-id",
            "cli-run",
            "--provider",
            "test",
            "--finalize",
            "--require-apply-ready",
            "--export",
            str(export_path),
        ],
    )

    assert result.exit_code == 1  # pending usage coverage blocks apply-ready
    payload = json.loads(result.output)
    assert payload["run_id"] == "cli-run"
    assert payload["ingest"]["definitions"] == 1
    assert payload["database"]["integrity"] == "ok"
    assert payload["finalize"]["lifecycle"] == "partial"
    assert payload["finalize"]["apply_ready"] is False
    assert export_path.exists()
    assert not export_path.with_name(export_path.name + ".tmp").exists()

    conn = connect(database, readonly=True)
    assert conn.execute("SELECT COUNT(*) FROM states").fetchone()[0] == 2
